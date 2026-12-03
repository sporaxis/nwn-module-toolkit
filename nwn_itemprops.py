"""Item properties in words: "Enhancement Bonus +3" instead of "PropertyName 6, CostValue 3".

Why it exists: an item's side panel showed only "Item properties 6" - how many, not which (a tester asked to see
them). An item's properties are numbers that point into the game's 2da tables; this module follows them.

How an item property is stored (BioWare Aurora "Item Format" document, section 4.4 "Item Property Struct") - one
struct per property in the item's PropertiesList:
    PropertyName   row of itempropdef.2da                       (what kind: Enhancement Bonus, Damage Bonus ...)
    Subtype        row of the 2da named in itempropdef's SubTypeResRef column    (which: Fire, Strength ...)
    CostTable      row of iprp_costtable.2da, whose Name column is a 2da name
    CostValue      row of that cost 2da                                          (how much: +3, 1d6 ...)
    Param1         row of iprp_paramtable.2da (255 = none), whose TableResRef column is a 2da name
    Param1Value    row of that param 2da
Each of those tables has a Name column holding a talk-table number (the text) and a Label column (a builder's short
name), used here when no talk table is loaded.

What it reads: the 2da copies the game would use (hak over module over base game - nwn_minimap.Resources) and the
talk tables the analysis used; what was looked up is kept in memory per analysis (_CACHE) until the analysis is run
again. What it writes: nothing. Limits: with no game folder set and no custom tables, the
names can't be looked up and each property is shown by its numbers ("property 6, subtype 0, value 3").
"""
from __future__ import annotations

import os
import re
import threading

import nwnlib as n

NO_PARAM = 255          # Param1 = 255 means "this property has no parameter" (Item Format document)
MAX_PROPS = 200         # an item has a handful; a damaged file can't make the panel list thousands


def _cols(t):
    """{upper-case column name: index}: 2da column names vary in case between tables."""
    return {c.upper(): i for i, c in enumerate(t.columns)}


def _cell(t, row, name):
    """The value of column `name` in line `row` (0-based position, as the game counts), or None for ****, a row past
    the end or no such column."""
    if t is None or row is None or not 0 <= row < len(t.rows):
        return None
    i = _cols(t).get(name.upper())
    vals = t.rows[row][1]
    v = vals[i] if i is not None and i < len(vals) else None
    return None if v in (None, "", "****") else v


def _int(v):
    """int(v) or None (a damaged value is shown as a number, never raised)."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class Namer:
    """Looks up item property names. One per request: tables are read once and kept while it lives.

    res: an nwn_minimap.Resources (read() gives the winning copy of a file). tlks: nwnlib.TlkSet or None."""

    def __init__(self, res, tlks=None):
        self.res = res
        self.tlks = tlks
        self._tables = {}
        self._texts = {}                   # talk-table number -> text, so a kept Namer asks the tables once

    def table(self, name):
        """The winning copy of name.2da as a TwoDA, or None (missing, unreadable, or no name given). Never raises."""
        key = (name or "").lower()
        if not key:
            return None
        if key in self._tables:
            return self._tables[key]
        try:
            data, _err = self.res.read(key, ("2da",))
            t = n.read_2da(n.decode_text(data)) if data is not None else None
        except Exception:  # noqa - a damaged table means "no names", not a failed panel
            t = None
        if t is not None:
            # only a table that was read is kept: one that could not be read just now (a hak moved away for a
            # moment) is asked for again next time, not remembered as missing until the next analysis
            self._tables[key] = t
        return t

    def text(self, t, row, columns=("Name",)):
        """The words for line `row` of table `t`: the talk-table text of the first column in `columns` that has one,
        else the row's Label, else "" (the caller then shows the number)."""
        for col in columns:
            ref = _int(_cell(t, row, col))
            if ref is not None and self.tlks is not None:
                s = self._texts.get(ref)
                if s is None:
                    try:
                        s = self.tlks.get(ref) or ""
                    except Exception:  # noqa
                        s = ""
                    if s:                                  # only a text that was found is kept (see table)
                        self._texts[ref] = s
                if s:
                    return re.sub(r"\s+", " ", s).strip()
        # "Label" is misspelt "Lable" in the game's own iprp_paramtable.2da
        return (_cell(t, row, "Label") or _cell(t, row, "Lable") or "").replace("_", " ").strip()

    def describe(self, prop):
        """One property in words. prop: dict of the struct's fields as text or numbers (PropertyName, Subtype,
        CostTable, CostValue, Param1, Param1Value). Returns e.g. "Damage Bonus: Fire 1d6"; parts that can't be looked
        up are shown as numbers. Never raises."""
        if not isinstance(prop, dict):
            return "property ?"
        pn = _int(prop.get("PropertyName"))
        sub, cv = _int(prop.get("Subtype")), _int(prop.get("CostValue"))
        ct, p1, p1v = _int(prop.get("CostTable")), _int(prop.get("Param1")), _int(prop.get("Param1Value"))
        defs = self.table("itempropdef")
        # GameStrRef is the wording the game shows on the item; Name is the toolset's list entry
        name = self.text(defs, pn, ("GameStrRef", "Name")) if defs is not None else ""
        if not name:
            # no table or no such row: say what is stored (0 is a real row - Strength, +0 - so it is shown too),
            # so the builder can still look it up
            bits = [f"property {pn if pn is not None else '?'}"]
            if sub is not None:
                bits.append(f"subtype {sub}")
            if cv is not None:
                bits.append(f"value {cv}")
            if p1 not in (None, NO_PARAM) and p1v is not None:
                bits.append(f"parameter {p1v}")
            return ", ".join(bits)
        parts = []
        sub_tbl = _cell(defs, pn, "SubTypeResRef")
        if sub_tbl and sub is not None:
            parts.append(self.text(self.table(sub_tbl), sub) or f"subtype {sub}")
        # The cost table: itempropdef's CostTableResRef is what the game goes by (a row of iprp_costtable). A property
        # with none there (Keen, Haste) has no amount, whatever the item's own CostTable field holds; the item's
        # field is used only when a custom itempropdef has no such column.
        if "COSTTABLERESREF" in _cols(defs):
            ct = _int(_cell(defs, pn, "CostTableResRef"))
        cost_tbl = _cell(self.table("iprp_costtable"), ct, "Name") if ct is not None else None
        if cost_tbl and cv is not None:
            t = self.text(self.table(cost_tbl), cv)
            if t:
                parts.append(t)
            elif cv:
                parts.append(f"value {cv}")
        if p1 not in (None, NO_PARAM):
            par_tbl = _cell(self.table("iprp_paramtable"), p1, "TableResRef")
            t = self.text(self.table(par_tbl), p1v) if par_tbl else ""
            if t:
                parts.append(t)
            elif p1v:
                parts.append(f"parameter {p1v}")
        return name + (": " + " ".join(parts) if parts else "")


def from_fields(rows, prefix=""):
    """The property structs of one item out of an index's field rows.

    rows: (path, label, type, value) rows of the item's file (as nwn_analysis.object_details reads them); prefix: the
    item's own path prefix inside that file ("" for a blueprint, "Creature List[2]/Equip_ItemList[0]/" for an item a
    placed creature wears). Returns [dict(field -> value)] in list order, at most MAX_PROPS; properties of an item
    nested deeper (an item inside this container) are not this item's and are left out."""
    props = {}
    for path, label, _typ, value in rows:
        rest = path[len(prefix):]
        m = re.fullmatch(r"PropertiesList\[(\d+)\]/[^/]+", rest)
        if m:
            props.setdefault(int(m.group(1)), {})[label] = value
    return [props[i] for i in sorted(props)][:MAX_PROPS]


_CACHE = {}             # {(index file, its time and size): Namer with its tables and texts} - see describe_all
_CACHE_LOCK = threading.Lock()      # one look-up at a time: a kept Namer is shared, its opener is not re-entrant
_CACHE_MAX = 4          # analyses kept; the oldest goes first


class _Lazy:
    """Opens the analysis' files only when a table or a text isn't known yet, and closes them when told to.

    A Namer kept between clicks holds one of these: an item panel then costs no file reading once its tables are
    in (a 16 MB itempropdef took 1.6 s a click before - an adversarial pass), and nothing stays open between
    clicks, so Clear / Delete can still remove the analysis on Windows."""

    def __init__(self):
        self.db = None
        self._res = self._tlks = None

    def read(self, name, exts):
        """nwn_minimap.Resources.read through a Resources opened on first use."""
        if self._res is None:
            import nwn_minimap
            meta = dict(self.db.execute("SELECT key, value FROM meta").fetchall())
            self._res = nwn_minimap.Resources(self.db, meta.get("nwn_root") or None)
        return self._res.read(name, exts)

    def get(self, ref):
        """The talk-table text of ref ("" when no table has it), tables opened on first use."""
        if self._tlks is None:
            import nwn_palette
            meta = dict(self.db.execute("SELECT key, value FROM meta").fetchall())
            self._tlks = nwn_palette._talk_tables(meta)[0]
        return self._tlks.get(ref)

    def close(self):
        """Close whatever was opened and forget the connection. Never raises."""
        try:
            if self._res is not None:
                self._res.close()
        except Exception:  # noqa
            pass
        self.db = self._res = self._tlks = None


def _index_key(db):
    """(index file, modified time, size) of the sqlite connection `db`, or None: what a cached Namer belongs to.
    A re-analysis rewrites the index, so its key changes and the old names are dropped."""
    try:
        path = next(r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main")
        st = os.stat(path)
        return (path, st.st_mtime_ns, st.st_size) if path else None
    except Exception:  # noqa
        return None


def describe_all(db, props):
    """[text] for the property structs `props` (from_fields) of an item in the analysis `db` (read-only index).
    Tables and talk-table texts already looked up for this analysis are reused (_CACHE); files are opened only for
    what is new and closed before returning. Safe to call from several threads (one look-up at a time). Never raises: on any failure each property is shown by its numbers."""
    if not props:
        return []
    with _CACHE_LOCK:
        return _describe_all(db, props)


def _describe_all(db, props):
    """describe_all's work, with _CACHE_LOCK held."""
    key = _index_key(db)
    nm = _CACHE.get(key) if key else None
    if nm is None:
        nm = Namer(_Lazy(), None)
        nm.tlks = nm.res                   # the same lazy opener answers both read() and get()
        if key:
            while len(_CACHE) >= _CACHE_MAX:
                _CACHE.pop(next(iter(_CACHE)))
            _CACHE[key] = nm
    try:
        nm.res.db = db
        return [nm.describe(p) for p in props]
    except Exception:  # noqa - the side panel must still open
        _CACHE.pop(key, None)
        plain = Namer(_NoResources(), None)
        return [plain.describe(p) for p in props]
    finally:
        nm.res.close()


class _NoResources:
    """Stands in when the analysis' files can't be opened: every table is "not found"."""

    def read(self, _name, _exts):
        return None, "not available"
