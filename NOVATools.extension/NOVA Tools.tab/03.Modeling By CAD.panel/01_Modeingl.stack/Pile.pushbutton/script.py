# -*- coding: utf-8 -*-
__title__ = "Auto Pile"
__author__ = "NOVA Tools"
"""Auto Pile v3 — Production-grade.
NOVA Design | Revit 2026 | IronPython 2.7

Interactive CAD pick, fully parametric type duplication,
overlap prevention with update-first logic.
"""

import os
import io
import math
import clr

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms, script

import System
from System.Collections.Generic import List as NetList
from System.Windows.Controls import (
    ComboBoxItem, TextBlock, StackPanel as WpfStackPanel,
    Border as WpfBorder, Orientation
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
TOLERANCE_FT = 5.0 / 304.8       # 5 mm for dimension matching
OVERLAP_TOL = 0.05                # ~15 mm for overlap detection

SHAPE_ISHAPE = "I-Shape"
SHAPE_ROUND = "Round"

# Candidate parameter names — STRICT SEPARATION
# Vertical pile length (NOT cross-section)
LENGTH_NAMES = [
    "Foundation Thickness",          # CRITICAL: I-Shape pile depth
    "Pile Length", "Pile Depth",
    "Length",                        # Round Pipe pile depth
    "Cut Length", "L",
    u"\u0e04\u0e27\u0e32\u0e21\u0e22\u0e32\u0e27",   # ความยาว
    u"\u0e22\u0e32\u0e27",                             # ยาว
]
ROUND_DIM_NAMES = [
    "B", "b", "D", "d", "Diameter", "Pile Diameter",
    u"\u0e40\u0e2a\u0e49\u0e19\u0e1c\u0e48\u0e32\u0e28\u0e39\u0e19\u0e22\u0e4c\u0e01\u0e25\u0e32\u0e07",
    "Dimension",
]
# Cross-section Width (NOT vertical length)
ISHAPE_W_NAMES = [
    "B", "b", "Width", "dim1",
    u"\u0e04\u0e27\u0e32\u0e21\u0e01\u0e27\u0e49\u0e32\u0e07",   # ความกว้าง
    u"\u0e01\u0e27\u0e49\u0e32\u0e07",                             # กว้าง
    u"\u0e02\u0e19\u0e32\u0e14\u0e40\u0e2a\u0e32",                 # ขนาดเสา
    u"\u0e02\u0e19\u0e32\u0e14\u0e40\u0e2a\u0e32\u0e44\u0e2d",     # ขนาดเสาไอ
    u"\u0e02\u0e19\u0e32\u0e14",                                   # ขนาด
]
# Cross-section Depth/Thickness (NOT vertical length)
ISHAPE_D_NAMES = [
    "H", "h", "Depth", "Thickness", "dim2",
    u"\u0e04\u0e27\u0e32\u0e21\u0e2b\u0e19\u0e32",               # ความหนา
    u"\u0e04\u0e27\u0e32\u0e21\u0e25\u0e36\u0e01",               # ความลึก
    u"\u0e25\u0e36\u0e01",                                         # ลึก
    u"\u0e2b\u0e19\u0e32",                                         # หนา
    u"\u0e02\u0e19\u0e32\u0e14\u0e40\u0e2a\u0e32",                 # ขนาดเสา
    u"\u0e02\u0e19\u0e32\u0e14\u0e40\u0e2a\u0e32\u0e44\u0e2d",     # ขนาดเสาไอ
    u"\u0e02\u0e19\u0e32\u0e14",                                   # ขนาด
]

# Name-based keywords for robust family detection (all lowercase)
ISHAPE_KEYWORDS = [
    "i-shape", "i shape", "square", "rectangular",
    u"\u0e44\u0e2d",               # ไอ
    u"\u0e15\u0e31\u0e27\u0e44\u0e2d",           # ตัวไอ
    u"\u0e2a\u0e35\u0e48\u0e40\u0e2b\u0e25\u0e35\u0e48\u0e22\u0e21",  # สี่เหลี่ยม
]
ROUND_KEYWORDS = [
    "round", "circle", "spun",
    u"\u0e01\u0e25\u0e21",         # กลม
]

# --- Colors ---
CLR_TEXT = WpfColor.FromRgb(61, 79, 99)
CLR_SOFT = WpfColor.FromRgb(137, 153, 171)
CLR_GREEN = WpfColor.FromRgb(39, 174, 96)
CLR_BLUE = WpfColor.FromRgb(44, 111, 172)
CLR_SEP = WpfColor.FromRgb(228, 233, 238)


# ======================================================================
# CAD Layer Collection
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
            is_pt = False
            if isinstance(g, DB.Arc):
                try:
                    if g.IsCyclic:
                        is_pt = True
                except Exception:
                    pass
            elif isinstance(g, DB.Point):
                is_pt = True
            elif isinstance(g, DB.Line):
                if g.Length < 1.0 / 304.8:
                    is_pt = True
            if is_pt:
                counts[cat.Name] = counts.get(cat.Name, 0) + 1
    out = [(n, c) for n, c in counts.items() if c > 0]
    out.sort(key=lambda x: -x[1])
    return out


# ======================================================================
# Extract Points
# ======================================================================
def extract_points(cad_link, layer_name):
    pts = []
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
            pt = None
            if isinstance(g, DB.Arc):
                try:
                    if g.IsCyclic:
                        pt = g.Center
                except Exception:
                    pass
            elif isinstance(g, DB.Point):
                pt = g.Coord
            elif isinstance(g, DB.Line):
                if g.Length < 1.0 / 304.8:
                    pt = g.GetEndPoint(0)
            if pt:
                pts.append(DB.XYZ(pt.X, pt.Y, pt.Z))
    return pts


# ======================================================================
# Levels
# ======================================================================
def collect_levels():
    lvs = DB.FilteredElementCollector(doc).OfClass(DB.Level).ToElements()
    out = [(lv, lv.Name) for lv in lvs]
    out.sort(key=lambda x: x[0].Elevation)
    return out


# ======================================================================
# Parameter Helpers
# ======================================================================
def _par_val(el, name):
    p = el.LookupParameter(name)
    if p and p.HasValue and p.StorageType == DB.StorageType.Double:
        return p.AsDouble()
    return None


def _set_par(el, name, val):
    """Try to set a named parameter. Returns True if succeeded."""
    try:
        p = el.LookupParameter(name)
        if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
            p.Set(val)
            return True
    except Exception:
        pass
    return False


def _type_name(ft):
    try:
        p = ft.get_Parameter(DB.BuiltInParameter.ALL_MODEL_TYPE_NAME)
        if p and p.AsString():
            return p.AsString()
    except Exception:
        pass
    return "Pile"


# ======================================================================
# Find Base Type (any existing pile of the right shape)
# ======================================================================
def _all_pile_symbols():
    """Collect FamilySymbol objects from StructuralFoundation (and Columns).

    Uses OfClass(FamilySymbol) so every returned element has
    a guaranteed .Family.Name accessor.
    """
    found = list(
        DB.FilteredElementCollector(doc)
        .OfClass(DB.FamilySymbol)
        .OfCategory(DB.BuiltInCategory.OST_StructuralFoundation)
        .ToElements()
    )
    try:
        cols = list(
            DB.FilteredElementCollector(doc)
            .OfClass(DB.FamilySymbol)
            .OfCategory(DB.BuiltInCategory.OST_StructuralColumns)
            .ToElements()
        )
        found.extend(cols)
    except Exception:
        pass
    return found


def _symbol_full_name(sym):
    """Return 'FamilyName TypeName' in lowercase for keyword matching."""
    try:
        return (sym.Family.Name + u" " + sym.Name).lower()
    except Exception:
        return u""


def find_base_type_round():
    """Find any existing round pile FamilySymbol to clone from.

    PURE NAME-BASED search — zero parameter checks.
    Returns the first symbol whose name contains a round keyword.
    """
    for sym in _all_pile_symbols():
        full = _symbol_full_name(sym)
        if any(kw in full for kw in ROUND_KEYWORDS):
            return sym
    return None


def find_base_type_ishape():
    """Find any existing I-shape pile FamilySymbol to clone from.

    PURE NAME-BASED search — zero parameter checks.
    Returns the first symbol whose name contains an I-shape keyword.
    """
    for sym in _all_pile_symbols():
        full = _symbol_full_name(sym)
        if any(kw in full for kw in ISHAPE_KEYWORDS):
            return sym
    return None


def find_exact_type_round(dia_ft):
    """Find type matching exact diameter."""
    for t in _all_pile_symbols():
        for n in ROUND_DIM_NAMES:
            v = _par_val(t, n)
            if v is not None and abs(v - dia_ft) < TOLERANCE_FT:
                return t
    return None


def find_exact_type_ishape(w_ft, d_ft):
    """Find type matching exact W x D."""
    ws, wL = min(w_ft, d_ft), max(w_ft, d_ft)
    for t in _all_pile_symbols():
        tw, td = None, None
        for n in ISHAPE_W_NAMES:
            tw = _par_val(t, n)
            if tw is not None:
                break
        for n in ISHAPE_D_NAMES:
            td = _par_val(t, n)
            if td is not None:
                break
        if tw is None or td is None:
            continue
        ts, tL = min(tw, td), max(tw, td)
        if abs(ts - ws) < TOLERANCE_FT and abs(tL - wL) < TOLERANCE_FT:
            return t
    return None


# ======================================================================
# Parametric Duplicate — create any pile size on the fly
# ======================================================================
def _force_set_all(el, names, val):
    """Force-set ALL matching params, not just the first."""
    ok = False
    for n in names:
        try:
            if _set_par(el, n, val):
                ok = True
        except Exception:
            pass
    return ok


def _force_set_length(el, length_ft):
    """Aggressively set pile length on element (Type or Instance).

    THREE-TIER STRATEGY:
    1. Named search: try ALL known length-related param names.
    2. Brute-force: scan ALL Double params on instance + type.
    3. Warning: print visible output if ALL methods fail.
    """
    PILE_LEN_NAMES = [
        "Foundation Thickness",
        "Pile Length", "Pile Depth",
        "Length", "L",
        "Cut Length",
        "Depth", "Thickness",
        u"\u0e04\u0e27\u0e32\u0e21\u0e22\u0e32\u0e27",   # ความยาว
        u"\u0e04\u0e27\u0e32\u0e21\u0e25\u0e36\u0e01",   # ความลึก
        u"\u0e22\u0e32\u0e27",                             # ยาว
    ]

    # Collect both instance and type elements to search
    targets = [el]
    try:
        type_el = doc.GetElement(el.GetTypeId())
        if type_el and type_el.Id != el.Id:
            targets.append(type_el)
    except Exception:
        pass

    ok = False

    # TIER 1: Named parameter search (set ALL that match)
    for target in targets:
        for n in PILE_LEN_NAMES:
            try:
                p = target.LookupParameter(n)
                if p and not p.IsReadOnly:
                    if p.StorageType == DB.StorageType.Double:
                        p.Set(length_ft)
                        ok = True
                    elif p.StorageType == DB.StorageType.Integer:
                        # Some families store length in mm as integer
                        p.Set(int(round(length_ft * FEET_TO_METER * 1000)))
                        ok = True
            except Exception:
                pass

    if ok:
        return True

    # TIER 2: Brute-force — scan ALL parameters for any writable Double
    #         whose name hints at length/depth/thickness
    length_hints = ["len", "long", "depth", "thick", "height", "cut",
                    "pile", "found", u"\u0e22\u0e32\u0e27", u"\u0e25\u0e36\u0e01"]
    for target in targets:
        try:
            for p in target.Parameters:
                try:
                    if p.IsReadOnly:
                        continue
                    if p.StorageType != DB.StorageType.Double:
                        continue
                    pname = p.Definition.Name.lower()
                    if any(h in pname for h in length_hints):
                        p.Set(length_ft)
                        ok = True
                except Exception:
                    pass
        except Exception:
            pass

    if ok:
        return True

    # TIER 3: Total failure — print warning with param dump
    try:
        param_dump = []
        for target in targets:
            label = "Instance" if target == el else "Type"
            try:
                for p in target.Parameters:
                    try:
                        ro = "RO" if p.IsReadOnly else "RW"
                        st = str(p.StorageType)
                        nm = p.Definition.Name
                        param_dump.append(
                            u"  [{}] {} ({}) {}".format(label, nm, st, ro))
                    except Exception:
                        pass
            except Exception:
                pass
        dump_str = u"\n".join(param_dump[:30])  # Limit output
        print(u"WARNING: Length parameter NOT FOUND!")
        print(u"Target length: {:.1f}m".format(length_ft * FEET_TO_METER))
        print(u"Available params:\n{}".format(dump_str))
    except Exception:
        print(u"WARNING: Length parameter NOT FOUND (dump failed).")

    return False

def get_or_create_round_type(dia_ft, len_ft):
    """Find or duplicate a round pile type with exact diameter."""
    dia_cm = int(round(dia_ft * FEET_TO_METER * 100))
    len_m = int(round(len_ft * FEET_TO_METER))
    target_name = u"Round_Pile_D{}cm".format(dia_cm)

    # 1. Already exists by name?
    existing = _find_type_by_name(target_name)
    if existing:
        try:
            _force_set_all(existing, ROUND_DIM_NAMES, dia_ft)
        except Exception:
            pass
        return existing

    # 2. Exact diameter match in project?
    exact = find_exact_type_round(dia_ft)
    if exact:
        return exact

    # 3. Duplicate from any round base, or ANY symbol as fallback
    base = find_base_type_round()
    if not base:
        all_syms = _all_pile_symbols()
        base = all_syms[0] if all_syms else None
    if not base:
        return None

    try:
        nt = base.Duplicate(target_name)
        try:
            _force_set_all(nt, ROUND_DIM_NAMES, dia_ft)
        except Exception:
            pass
        return nt
    except Exception:
        return None


def get_or_create_ishape_type(w_ft, d_ft, len_ft):
    """Find or duplicate an I-shape pile type with exact W x D."""
    w_cm = int(round(w_ft * FEET_TO_METER * 100))
    d_cm = int(round(d_ft * FEET_TO_METER * 100))
    target_name = u"I_Pile_{}x{}cm".format(w_cm, d_cm)

    existing = _find_type_by_name(target_name)
    if existing:
        try:
            _force_set_all(existing, ISHAPE_W_NAMES, w_ft)
            _force_set_all(existing, ISHAPE_D_NAMES, d_ft)
        except Exception:
            pass
        return existing

    exact = find_exact_type_ishape(w_ft, d_ft)
    if exact:
        return exact

    base = find_base_type_ishape()
    if not base:
        all_syms = _all_pile_symbols()
        base = all_syms[0] if all_syms else None
    if not base:
        return None

    try:
        nt = base.Duplicate(target_name)
        try:
            _force_set_all(nt, ISHAPE_W_NAMES, w_ft)
            _force_set_all(nt, ISHAPE_D_NAMES, d_ft)
        except Exception:
            pass
        return nt
    except Exception:
        return None


def _find_type_by_name(name):
    for t in _all_pile_symbols():
        if _type_name(t) == name:
            return t
    return None


# ======================================================================
# Set Pile Length (Instance vs Type)
# ======================================================================
def set_pile_length(inst, length_ft):
    # Try instance params first
    for name in LENGTH_NAMES:
        p = inst.LookupParameter(name)
        if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
            p.Set(length_ft)
            return True

    # Fallback: type param → duplicate
    pile_type = doc.GetElement(inst.GetTypeId())
    if not pile_type:
        return False
    for name in LENGTH_NAMES:
        p = pile_type.LookupParameter(name)
        if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
            length_m = int(round(length_ft * FEET_TO_METER))
            old_name = _type_name(pile_type)
            new_name = old_name + u"_L{}m".format(length_m)
            ex = _find_type_by_name(new_name)
            if ex:
                inst.ChangeTypeId(ex.Id)
                return True
            try:
                nt = pile_type.Duplicate(new_name)
                tp = nt.LookupParameter(name)
                if tp and not tp.IsReadOnly:
                    tp.Set(length_ft)
                inst.ChangeTypeId(nt.Id)
                return True
            except Exception:
                return False
    return False


# ======================================================================
# Set Embedment
# ======================================================================
def set_embedment(inst, embed_ft):
    bips = [
        DB.BuiltInParameter.FAMILY_BASE_LEVEL_OFFSET_PARAM,
        DB.BuiltInParameter.INSTANCE_FREE_HOST_OFFSET_PARAM,
        DB.BuiltInParameter.FLOOR_HEIGHTABOVELEVEL_PARAM,
    ]
    for bip in bips:
        try:
            p = inst.get_Parameter(bip)
            if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
                p.Set(embed_ft)
                return True
        except Exception:
            continue
    return False


# ======================================================================
# CSV Parsing
# ======================================================================
def parse_csv_points(filepath):
    """Parse a CSV file for pile coordinates.

    Expects: Column B (index 1) = X (m), Column C (index 2) = Y (m).
    Skips header row.  Returns list of DB.XYZ in feet.
    """
    pts = []
    with io.open(filepath, "r", encoding="utf-8-sig") as f:
        first = True
        for raw_line in f:
            if first:
                first = False
                continue
            line = raw_line.strip()
            if not line:
                continue
            cols = line.split(",")
            if len(cols) < 3:
                continue
            try:
                x_m = float(cols[1].strip())
                y_m = float(cols[2].strip())
            except (ValueError, IndexError):
                continue
            pts.append(DB.XYZ(x_m * METER_TO_FEET,
                              y_m * METER_TO_FEET, 0))
    return pts


# ======================================================================
# Pile Element Detection (Footing Protection)
# ======================================================================
PILE_KEYWORDS = ["pile", u"\u0e40\u0e02\u0e47\u0e21", u"\u0e40\u0e2a\u0e32\u0e40\u0e02\u0e47\u0e21", u"\u0e40\u0e2a\u0e32\u0e44\u0e2d"]


def _is_pile_element(el):
    """Return True if the element's family name looks like a pile.

    Footings / \u0e10\u0e32\u0e19\u0e23\u0e32\u0e01 that do NOT contain pile keywords are ignored.
    """
    name_parts = []
    try:
        sym = el.Symbol
        if sym:
            try:
                name_parts.append(sym.Family.Name)
            except Exception:
                pass
            name_parts.append(_type_name(sym))
    except Exception:
        pass
    try:
        name_parts.append(el.Name)
    except Exception:
        pass
    combined = u" ".join(name_parts).lower()
    for kw in PILE_KEYWORDS:
        if kw in combined:
            return True
    return False


# ======================================================================
# Overlap Detection
# ======================================================================
def find_existing_at(pt):
    """Find pile instance within OVERLAP_TOL of (X, Y).

    Only returns elements that look like piles (keyword match).
    Footings at the same location are ignored so they are never
    deleted or updated.
    """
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
        if not _is_pile_element(e):
            continue  # Skip footings
        try:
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
# Place / Update — strict element tracking (NO CAD counts)
# ======================================================================
def run_placement(points, pile_type, level, embed_ft, pile_len_ft, label):
    """Place or update piles.

    1. FORCES Symbol change on existing piles.
    2. AGGRESSIVE length setting on both Type and Instance.
    3. Regenerates doc after Symbol swap to apply geometry.
    """
    disp = label  # Use the label from generate (e.g. 'Dia35cm')
    len_txt = u"{:.1f}m".format(pile_len_ft * FEET_TO_METER)

    summary_tracker = {}

    if not pile_type.IsActive:
        pile_type.Activate()
        doc.Regenerate()

    processed_points = []

    for pt in points:
        # Skip duplicates
        is_duplicate = False
        for pp in processed_points:
            dx = pt.X - pp.X
            dy = pt.Y - pp.Y
            if math.sqrt(dx * dx + dy * dy) < OVERLAP_TOL:
                is_duplicate = True
                break
        if is_duplicate:
            continue
        processed_points.append(pt)

        existing = find_existing_at(pt)

        if existing:
            # ── UPDATE existing pile ──
            # STEP 1: Force Symbol change
            try:
                existing.Symbol = pile_type
            except Exception:
                try:
                    existing.ChangeTypeId(pile_type.Id)
                except Exception:
                    pass

            # STEP 2: Force geometry refresh
            doc.Regenerate()

            # STEP 3: Set embedment
            try:
                set_embedment(existing, embed_ft)
            except Exception:
                pass

            # STEP 4: Aggressive length on instance
            len_ok = _force_set_length(existing, pile_len_ft)

            # STEP 5: Force Regenerate after ALL param changes
            doc.Regenerate()

            # Track
            status_txt = "Updated"
            if not len_ok:
                status_txt = "Updated (LEN FAIL)"
            if disp not in summary_tracker:
                summary_tracker[disp] = {
                    "Created": 0, "Updated": 0, "Length": len_txt
                }
            summary_tracker[disp]["Updated"] += 1

        else:
            # ── CREATE new pile ──
            inst = None
            try:
                inst = doc.Create.NewFamilyInstance(
                    pt, pile_type, level,
                    DB.Structure.StructuralType.Footing)
            except Exception:
                inst = None

            if inst is not None:
                try:
                    set_embedment(inst, embed_ft)
                except Exception:
                    pass

                # Aggressive length on instance
                len_ok = _force_set_length(inst, pile_len_ft)

                # Force Regenerate
                doc.Regenerate()

                if not len_ok:
                    print(u"WARNING: New pile length not set.")

                if disp not in summary_tracker:
                    summary_tracker[disp] = {
                        "Created": 0, "Updated": 0, "Length": len_txt
                    }
                summary_tracker[disp]["Created"] += 1

    # Build report
    report = []
    for pile_name, data in sorted(summary_tracker.items()):
        lt = data["Length"]
        if data["Created"] > 0:
            report.append({"name": pile_name, "length": lt,
                           "status": "Created", "count": data["Created"]})
        if data["Updated"] > 0:
            report.append({"name": pile_name, "length": lt,
                           "status": "Updated", "count": data["Updated"]})
    return report


# ======================================================================
# Window
# ======================================================================
class AutoPileWindow(forms.WPFWindow):

    def __init__(self):
        xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
        forms.WPFWindow.__init__(self, xaml_path)
        self._load_icon()
        self._cad = None
        self.input_mode = None    # 'CAD' or 'CSV'
        self._csv_path = None
        self._csv_points = []
        self._family_symbols = []  # parallel list of FamilySymbol
        self._cfg = script.get_config()
        self._fill_levels()
        self._fill_base_families()
        self._load_config()
        # Sync dimension panels THEN attach handler
        self._on_base_changed(None, None)
        self.cmb_base_family.SelectionChanged += self._on_base_changed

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
        """Populate BASE FAMILY ComboBox — ONE entry per Family.

        Groups by Family.Name so user sees:
          M_Pile-Steel Pipe
          DIV02420_Pile_I-Shape
        NOT all individual types.
        Stores the FIRST FamilySymbol of each family as base for duplication.
        """
        import traceback
        try:
            self._family_symbols = []
            net_display = NetList[System.String]()
            seen_families = {}  # family_id -> True

            # Collect BOTH Foundations and Columns
            all_symbols = []
            try:
                founds = DB.FilteredElementCollector(doc) \
                    .OfCategory(DB.BuiltInCategory.OST_StructuralFoundation) \
                    .OfClass(DB.FamilySymbol).ToElements()
                for f in founds:
                    all_symbols.append(f)
            except Exception:
                pass
            try:
                cols = DB.FilteredElementCollector(doc) \
                    .OfCategory(DB.BuiltInCategory.OST_StructuralColumns) \
                    .OfClass(DB.FamilySymbol).ToElements()
                for c in cols:
                    all_symbols.append(c)
            except Exception:
                pass

            for s in all_symbols:
                try:
                    # Get Family ID to check uniqueness
                    fam_id = s.Family.Id
                    try:
                        fam_key = int(fam_id.Value)
                    except Exception:
                        fam_key = int(fam_id.IntegerValue)

                    # Skip if we already have this family
                    if fam_key in seen_families:
                        continue
                    seen_families[fam_key] = True

                    # Get Family name via BuiltInParameter
                    fp = s.get_Parameter(
                        DB.BuiltInParameter.SYMBOL_FAMILY_NAME_PARAM)
                    fn = fp.AsString() if fp else ""
                    if not fn:
                        fn = "Family"
                    display = System.String.Copy(fn)
                except Exception:
                    try:
                        eid = s.Id.Value
                    except Exception:
                        eid = s.Id.IntegerValue
                    display = System.String.Concat("ID_", eid.ToString())

                self._family_symbols.append(s)
                net_display.Add(display)

            # Bind .NET collection to WPF
            self.cmb_base_family.ItemsSource = net_display

            if net_display.Count > 0:
                self.cmb_base_family.SelectedIndex = 0
            else:
                forms.alert(
                    "No Foundation or Column families found.",
                    title="NOVA Auto Pile")

        except Exception:
            forms.alert(
                "Error populating families:\n" + traceback.format_exc(),
                title="NOVA Debug")

    def _fill_cad_layers(self, restore_name=None):
        layers = collect_cad_layers(self._cad)
        self.cmb_cad_layer.Items.Clear()
        sel_idx = 0
        for i, (name, cnt) in enumerate(layers):
            ci = ComboBoxItem()
            ci.Content = u"{} ({} items)".format(name, cnt)
            ci.Tag = name
            self.cmb_cad_layer.Items.Add(ci)
            if restore_name and name == restore_name:
                sel_idx = i
        if self.cmb_cad_layer.Items.Count > 0:
            self.cmb_cad_layer.SelectedIndex = sel_idx

    # ── Config Persistence ──
    def _save_config(self):
        """Save all UI values to pyrevit config.
        Save base family by Element ID (int) — avoids Thai strings.
        """
        try:
            base = self._sel_base()
            try:
                eid = base.Id.Value if base else -1
            except Exception:
                eid = base.Id.IntegerValue if base else -1
            self._cfg.base_fam_id = int(eid)
            self._cfg.layer_name = self._sel_layer() or ""
            s = self.cmb_level.SelectedItem
            self._cfg.level_name = s.Content if s else ""
            self._cfg.diameter = self.txt_diameter.Text
            self._cfg.width = self.txt_width.Text
            self._cfg.depth = self.txt_depth.Text
            self._cfg.pile_length = self.txt_pile_length.Text
            self._cfg.embedment = self.txt_embedment.Text
            script.save_config()
        except Exception:
            pass

    def _load_config(self):
        """Restore UI values from pyrevit config."""
        try:
            # Base family — match by Element ID
            saved_id = int(getattr(self._cfg, 'base_fam_id', -1))
            if saved_id > 0:
                for i, sym in enumerate(self._family_symbols):
                    try:
                        sid = sym.Id.Value
                    except Exception:
                        sid = sym.Id.IntegerValue
                    if int(sid) == saved_id:
                        self.cmb_base_family.SelectedIndex = i
                        break
            # Level
            saved_lvl = getattr(self._cfg, 'level_name', '')
            if saved_lvl:
                for i in range(self.cmb_level.Items.Count):
                    if self.cmb_level.Items[i].Content == saved_lvl:
                        self.cmb_level.SelectedIndex = i
                        break
            # Text fields
            v = getattr(self._cfg, 'diameter', '')
            if v:
                self.txt_diameter.Text = str(v)
            v = getattr(self._cfg, 'width', '')
            if v:
                self.txt_width.Text = str(v)
            v = getattr(self._cfg, 'depth', '')
            if v:
                self.txt_depth.Text = str(v)
            v = getattr(self._cfg, 'pile_length', '')
            if v:
                self.txt_pile_length.Text = str(v)
            v = getattr(self._cfg, 'embedment', '')
            if v:
                self.txt_embedment.Text = str(v)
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
        """Return selected FamilySymbol by index — no strings touched."""
        idx = self.cmb_base_family.SelectedIndex
        if 0 <= idx < len(self._family_symbols):
            return self._family_symbols[idx]
        return None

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
                    self._rrow(e["name"], e.get("length", u"\u2014"),
                               e["status"], str(e["count"]), scol))
        self.ReportArea.Visibility = Visibility.Visible

    def _rrow(self, name, length_txt, status, count, scol=None):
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
        g.Children.Add(_tb(length_txt, 1, CLR_BLUE, FontWeights.Medium))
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
    ROUND_KW = ["pipe", "round", "spun", "circular", "circle"]

    def _on_base_changed(self, sender, e):
        """Toggle Diameter vs Width/Depth based on selected family name."""
        try:
            sym = self._sel_base()
            if sym:
                fp = sym.get_Parameter(
                    DB.BuiltInParameter.SYMBOL_FAMILY_NAME_PARAM)
                fn = fp.AsString().lower() if fp else ""
            else:
                fn = ""
            is_round = any(kw in fn for kw in self.ROUND_KW)
        except Exception:
            is_round = False

        if is_round:
            self.pnl_round.Visibility = Visibility.Visible
            self.pnl_rect.Visibility = Visibility.Collapsed
        else:
            self.pnl_round.Visibility = Visibility.Collapsed
            self.pnl_rect.Visibility = Visibility.Visible

    def _toggle_input_ui(self, mode):
        """Show/hide UI elements + button styling based on input mode."""
        pick_style = self.FindResource("PickBtn")
        outline_style = self.FindResource("OutlineBtn")
        if mode == "CAD":
            self.lbl_cad_status.Visibility = Visibility.Visible
            self.lbl_csv_status.Visibility = Visibility.Collapsed
            self.pnl_cad_layer.Visibility = Visibility.Visible
            self.btn_pick_cad.Style = pick_style
            self.btn_browse_csv.Style = outline_style
        elif mode == "CSV":
            self.lbl_cad_status.Visibility = Visibility.Collapsed
            self.lbl_csv_status.Visibility = Visibility.Visible
            self.pnl_cad_layer.Visibility = Visibility.Collapsed
            self.btn_pick_cad.Style = outline_style
            self.btn_browse_csv.Style = pick_style

    def btn_pick_cad_click(self, sender, e):
        """Hide window, let user pick CAD link, then re-show."""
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
                self.input_mode = "CAD"
                try:
                    cad_name = el.Category.Name if el.Category else "CAD Link"
                except Exception:
                    cad_name = "CAD Link"
                self.lbl_cad_status.Text = cad_name
                self.lbl_cad_status.FontStyle = System.Windows.FontStyles.Normal
                self._fill_cad_layers()
                self._toggle_input_ui("CAD")
            else:
                self._warn("Selected element is not a CAD link.")
        except Exception:
            pass  # User cancelled pick
        self.ShowDialog()

    def btn_browse_csv_click(self, sender, e):
        """Browse for a CSV file and parse its coordinates."""
        self._hide_warn()
        csv_path = forms.pick_file(file_ext="csv")
        if not csv_path:
            return
        try:
            pts = parse_csv_points(csv_path)
        except Exception as ex:
            self._warn(u"CSV parse error: {}".format(str(ex)))
            return
        if not pts:
            self._warn("No valid coordinate rows found in CSV.")
            return
        self._csv_path = csv_path
        self._csv_points = pts
        self.input_mode = "CSV"
        fname = os.path.basename(csv_path)
        self.lbl_csv_status.Text = u"\u2713 {} ({} pts)".format(fname, len(pts))
        self.lbl_csv_status.FontStyle = System.Windows.FontStyles.Normal
        self._toggle_input_ui("CSV")

    def btn_generate_click(self, sender, e):
        self._hide_warn()

        if not self.input_mode:
            self._warn("Please select a CAD Link or browse a CSV file.")
            return

        level = self._sel_level()
        if not level:
            self._warn("Please select a Level.")
            return

        # --- Get selected base symbol directly ---
        base_symbol = self._sel_base()
        if not base_symbol:
            self._warn("Please select a Base Family.")
            return

        # --- Resolve points based on input mode ---
        points = []
        if self.input_mode == "CAD":
            if not self._cad:
                self._warn("Please select a CAD Link first.")
                return
            layer = self._sel_layer()
            if not layer:
                self._warn("Please select a CAD Layer.")
                return
            points = extract_points(self._cad, layer)
            if not points:
                self._warn(
                    u"No circles/points on layer '{}'.".format(layer))
                return
        elif self.input_mode == "CSV":
            if not self._csv_points:
                self._warn("No valid points in CSV. Browse a file first.")
                return
            points = self._csv_points

        embed_m = self._fval(self.txt_embedment, 0.10)
        embed_ft = -(embed_m * METER_TO_FEET)

        pile_len_m = self._fval(self.txt_pile_length, 21.0)
        pile_len_ft = pile_len_m * METER_TO_FEET

        # --- Detect round vs rect from UI panel ---
        is_round = (self.pnl_round.Visibility == Visibility.Visible)

        if is_round:
            dia_m = self._fval(self.txt_diameter, 0.40)
            w_m = dia_m
            d_m = dia_m
            dia_cm = int(round(dia_m * 100))
            target_name = u"Pile_Dia{}cm".format(dia_cm)
            shape_label = u"Dia{}cm".format(dia_cm)
        else:
            w_m = self._fval(self.txt_width, 0.26)
            d_m = self._fval(self.txt_depth, 0.26)
            w_cm = int(round(w_m * 100))
            d_cm = int(round(d_m * 100))
            target_name = u"Pile_{}x{}cm".format(w_cm, d_cm)
            shape_label = u"{}x{}cm".format(w_cm, d_cm)

        w_ft = w_m * METER_TO_FEET
        d_ft = d_m * METER_TO_FEET

        # Save settings before running
        self._save_config()

        # --- ALL Revit modifications inside ONE Transaction ---
        t = DB.Transaction(doc, "NOVA Auto Pile")
        t.Start()
        try:
            # --- Cross-section parameter lists ---
            if is_round:
                DIM_PARAMS = [
                    "B", "b", "D", "d", "Diameter",
                    "Pile Diameter", "Width", "Dimension",
                ]
            else:
                DIM_PARAMS = [
                    "B", "b", "Width", "Diameter", "D", "d",
                    "Pile Diameter", "dim1",
                ]
            DIM_D_PARAMS = [
                "H", "h", "Depth", "Thickness", "dim2",
            ]

            # --- Duplicate or find existing type ---
            existing_type = _find_type_by_name(target_name)
            if existing_type:
                pile_type = existing_type
            else:
                if not base_symbol.IsActive:
                    base_symbol.Activate()
                    doc.Regenerate()
                pile_type = base_symbol.Duplicate(target_name)

            # --- Set cross-section on Type ---
            _force_set_all(pile_type, DIM_PARAMS, w_ft)
            if not is_round:
                _force_set_all(pile_type, DIM_D_PARAMS, d_ft)

            # --- Set length on Type (aggressive: try ALL, not first-match) ---
            _force_set_length(pile_type, pile_len_ft)

            doc.Regenerate()

            # --- Place/update piles ---
            report = run_placement(
                points, pile_type, level,
                embed_ft, pile_len_ft, shape_label)
            t.Commit()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            self._warn(u"Error: {}".format(str(ex)))
            return

        self._show_report(report)

    def btn_close_click(self, sender, e):
        self.Close()


# ======================================================================
# Main — no pre-selection needed!
# ======================================================================
if __name__ == "__main__":
    AutoPileWindow().ShowDialog()
