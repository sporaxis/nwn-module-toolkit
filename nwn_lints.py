"""
nwn_lints.py - cheap checks for known NWN:EE pitfalls (evidence in docs/COMMUNITY_RESEARCH.md).

  resref_case     blueprint/instance resrefs with capital letters: in EE, GetResRef() returns the name as typed
                  (1.69 always returned lower case), so scripts comparing it to lower-case text stop matching
                  (Beamdog nwn-issues #132)
  portrait_prefix creatures whose portrait resref doesn't start with po_ (the game adds/expects it), and rows of a
                  custom portraits.2da whose po_<name><size> textures don't exist (portrait_files), or exist only as
                  po_<name>_<size> while the row lacks the underscore (portrait_underscore)
  area_tag        areas with an empty tag (reported to crash saved-character reloads on a PW) or a tag shared by
                  several areas (GetObjectByTag finds only one)
  include_depth   #include chains close to / over the compiler's nesting limit (16, or Settings > Compiler include
                  depth: nwn_compile.include_depth)
  identifier_load scripts whose includes bring in a very large number of names, close to the compiler's
                  identifier table limit (approximate count)
  hak_size        haks over (or near) the 2 GB ERF limit
Each check returns issue dicts shaped like the analysis' issues: severity, category, node, label, detail.

Entry point: run_all(db, g, base_names), called by nwn_analysis.run_analysis near the end of the analysis pass.
Reads the analysis index (sources, files, fields, twoda, scripts tables), the dependency graph's #include edges, and -
for hak_size only - the size of each hak file on disk (os.path.getsize; the hak is never opened). Writes nothing:
the caller adds the returned issues to the report.

Limits: the include and identifier counts are approximations from the index (see each function). resref_case,
portrait_prefix and area_tag look at the module's own files only, not haks.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict

import nwnlib as n

IDENTIFIER_LIMIT = 16384          # EE raised the compiler's identifier table from 8K (nwn.wiki, Major Changes in EE)
# a warning from 90% of it: the count is an estimate, and a large real package (the PRC: about 13,800 by this count,
# 84%) compiles - from 75% its 3,340 scripts were each a warning (trying the toolkit on the PRC's sources)
IDENTIFIER_WARN = 0.90
IDENTIFIER_GROUP = 25             # more scripts than this near the limit: one module warning, each script a note
# A declaration that starts in column 0: optional const, a type, then the declared name followed by =, ; or (.
#   "const int MAX_LEVEL = 40;" -> MAX_LEVEL    "void DoSpawn(object o)" -> DoSpawn    "struct pc_data gData;" -> gData
# Indented lines (locals inside functions) don't match, so this roughly counts the names a file adds at top level.
TOP_DECL = re.compile(r"^(?:const\s+)?(?:int|float|string|object|location|vector|effect|itemproperty|talent|event|"
                      r"json|sqlquery|cassowary|struct\s+\w+|void)\s+(\w+)\s*(?:=|;|\()", re.M)


def _module_sid(db):
    """The sources.id of the module itself (haks and overrides are other sources), or None."""
    r = db.execute("SELECT id FROM sources WHERE kind='module'").fetchone()
    return r[0] if r else None


def resref_case(db):
    """One warning listing the module's blueprint/instance resrefs (TemplateResRef / ResRef fields) that contain
    capital letters, or [] when there are none. db: the analysis index, sqlite3.Connection. Read-only."""
    sid = _module_sid(db)
    rows = db.execute("SELECT f.relpath, fi.path, fi.value FROM fields fi JOIN files f ON f.id=fi.file_id "
                      "WHERE f.source_id=? AND fi.type='resref' AND fi.label IN ('TemplateResRef','ResRef') "
                      "AND fi.value <> lower(fi.value)", (sid,)).fetchall()
    if not rows:
        return []
    names = sorted({v for _r, _p, v in rows})
    return [dict(severity="warning", category="resref_case", node="module", label="resrefs with capital letters",
                 detail=f"{len(names)} blueprint resref(s) contain capital letters (e.g. {', '.join(names[:6])}). In EE, "
                        "GetResRef() returns them as typed (1.69 returned lower case), so a script comparing "
                        "GetResRef(o) == \"lowercase\" no longer matches. Rename to lower case, or compare with "
                        "GetStringLowerCase(GetResRef(o)).",
                 # the text names six; All places lists every one with the file and field that holds it
                 places=[f"{v} - {r}: {p}" for r, p, v in sorted(rows, key=lambda x: (x[2], x[0], x[1]))][:1000])]


def _base_portrait_names(db):
    """The BaseResRef values (lower case) of the game's own portraits.2da, from the install recorded in the index (meta
    nwn_root); None without one or when it can't be read (then every row is judged, as before). A value the game's own
    table lists is the game's business wherever a copy puts it - the game ships rows for portraits that were cut or
    never made (ghost_, xaribethe_ ...), and a copy that inserts a row only shifts them. Never raises."""
    try:
        row_ = db.execute("SELECT value FROM meta WHERE key='nwn_root'").fetchone()
        if not row_ or not row_[0]:
            return None
        data = n.BaseGame(row_[0]).get("portraits.2da")
        if not data:
            return None
        t = n.read_2da(n.decode_text(data))
        col = next((i for i, c in enumerate(t.columns) if c.lower() == "baseresref"), None)
        if col is None:
            return None
        return {(vals[col] or "").lower() for _label, vals in t.rows if col < len(vals) and vals[col]}
    except Exception:  # noqa - a damaged or missing install only means nothing to compare with
        return None


def portraits(db, all_names):
    """portrait_prefix and portrait_files warnings.

    db: the analysis index, sqlite3.Connection. all_names: set of "resref.ext" names available anywhere (module, haks,
    override, base game). Checks the Portrait field of the module's creatures (.utc) and characters (.bic): the first
    50 get an issue each, then one more issue says how many others there are. Also the BaseResRef rows of the
    portraits.2da players get whose value the game's own table doesn't list (_base_portrait_names). Read-only."""
    out = []
    sid = _module_sid(db)
    # In SQL LIKE "_" matches any one character, so it is escaped ('po\_%') to mean a literal "po_" prefix.
    bad = db.execute("SELECT f.relpath, f.node, fi.value FROM fields fi JOIN files f ON f.id=fi.file_id "
                     "WHERE f.source_id=? AND f.ext IN ('utc','bic') AND fi.label='Portrait' AND fi.path='Portrait' "
                     "AND fi.value <> '' AND lower(fi.value) NOT LIKE 'po\\_%' ESCAPE '\\'", (sid,)).fetchall()
    for relpath, node, val in bad[:50]:
        out.append(dict(severity="warning", category="portrait_prefix", node=node, label=relpath,
                        detail=f"portrait '{val}' doesn't start with po_ - portrait files must be named "
                               f"po_<name><size>.tga (e.g. po_{val}m.tga) or the portrait shows blank"))
    if len(bad) > 50:
        # the cap keeps the issue list readable; one summary row says the problem is bigger than what is listed
        out.append(dict(severity="warning", category="portrait_prefix", node="module", label="module",
                        detail=f"{len(bad) - 50} more creature(s)/character(s) have a portrait that doesn't start "
                               f"with po_ ({len(bad)} in all; only the first 50 are listed above)",
                        places=[f"{relpath}: portrait '{val}'" for relpath, _n, val in bad[50:1050]],
                        place_nodes=[node for _r, node, _v in bad[50:1050]]))
    # portraits.2da rows whose textures are missing - in the copy players get (the first-listed hak's, else the
    # module's: nwnlib.source_rank; an override folder's copy is the builder's or the server's, never the players'),
    # leaving out values the game's own table lists (_base_portrait_names; a tester's report)
    win = db.execute("SELECT f.id FROM files f JOIN sources s ON s.id=f.source_id WHERE lower(f.resref)='portraits' "
                     f"AND f.ext='2da' AND s.kind IN ('hak', 'module') ORDER BY {n.source_rank_sql()}, s.id "
                     "LIMIT 1").fetchone()
    rows = db.execute("SELECT row, value FROM twoda WHERE file_id=? AND name='portraits' AND lower(col)='baseresref' "
                      "ORDER BY CAST(row AS INTEGER)", (win[0],)).fetchall() if win else []
    game = _base_portrait_names(db) if rows else None
    missing, seen, under = [], set(), []
    import json
    try:
        gone = json.loads((db.execute("SELECT value FROM meta WHERE key='haks_missing'").fetchone() or ["[]"])[0])
    except (ValueError, TypeError):
        gone = []
    for row, base in rows:
        if row in seen:                    # a table with two BaseResRef columns: the first one counts, once per row
            continue
        seen.add(row)
        if not base or base == "****":    # "****" is the 2da notation for an empty cell
            continue
        b = base.lower()
        if game is not None and b in game:
            continue
        # the game appends a size letter (h, l, m, s, t) to po_<BaseResRef>; any one of them counts as present
        if not any(f"po_{b}{sz}.{e}" in all_names for sz in "hlmst" for e in ("tga", "dds")):
            # the pictures are there, but named with an underscore before the size letter (po_fish01_m) while the
            # row says "fish01": the game puts the size letter straight after BaseResRef (nwn.wiki portraits.2da:
            # "the filename without the po_ prefix or the size value"; the game's own rows end in the underscore
            # themselves: "aribeth_"), so THROUGH THIS ROW the portrait is blank, while an object that names the
            # picture itself still shows it - which is why a tester saw them in game. Its own finding with its own
            # category (never mixed into the "no picture" count the audit compares), saying exactly what differs.
            have = sorted(f"po_{b}_{sz}" for sz in "hlmst" if any(f"po_{b}_{sz}.{e}" in all_names for e in ("tga", "dds")))
            if have and not gone:      # with a listed hak not loaded the row's real picture may be in it: "missing",
                under.append((row, b, have[0]))            # as a note that says so (below), never this warning
            else:
                missing.append((row, b))
    if under:
        out.append(dict(severity="warning", category="portrait_underscore", node="2da:portraits", label="portraits.2da",
                        detail=(f"{len(under)} portrait row(s) name pictures that exist only with an underscore before "
                                f"the size letter (e.g. " +
                                ", ".join(f"row {r} {b}: {h_} found, po_{b}m looked for" for r, b, h_ in under[:4]) +
                                "): the game adds the size letter straight after BaseResRef, so chosen through this "
                                "row the portrait is blank; an object that names the picture itself still shows it"),
                        places=[f"row {r}: {b} - found {h_}, the row needs BaseResRef {b}_" for r, b, h_ in under[:1000]]))
    if missing:
        detail = (f"{len(missing)} portrait row(s) have no po_<name><size> texture in the module, haks, override or "
                  f"game (e.g. " + ", ".join(f"row {r} {b}" for r, b in missing[:6]) + "): those portraits show blank")
        if game is None:
            detail += (" (the game's own portraits.2da couldn't be read, so rows the game itself ships are included - "
                       "set the NWN install folder in Settings)")
        if gone:
            detail += f" ({len(gone)} hak(s) not loaded - the pictures, or the copy of the table the game uses, may be there)"
        # every row, not only the six in the text: in `places` (the Issues page's "All N places", up to 1,000) and
        # `rows` (all of them; nwn_analysis moves them to reports/portraits_missing.csv) - a tester with 5,994 such
        # rows could see six and nothing else. The detail is unchanged so by-design ticks still match.
        out.append(dict(severity="info" if gone else "warning", category="portrait_files", node="2da:portraits",
                        label="portraits.2da", detail=detail,
                        places=[f"row {r}: {b} - no po_{b}h/l/m/s/t picture" for r, b in missing[:1000]]
                        + ([f"... and {len(missing) - 1000:,} more rows: all are in reports/portraits_missing.csv"]
                           if len(missing) > 1000 else []),
                        rows=[dict(row=r, base_resref=b, pictures=" ".join(f"po_{b}{sz}" for sz in "hlmst"))
                              for r, b in missing]))
    return out


def area_tags(db):
    """area_tag issues for the module's areas (.are): an error per empty tag, a warning per tag shared by several
    areas. db: the analysis index, sqlite3.Connection. Read-only."""
    out = []
    sid = _module_sid(db)
    rows = db.execute("SELECT f.resref, f.node, fi.value FROM fields fi JOIN files f ON f.id=fi.file_id "
                      "WHERE f.source_id=? AND f.ext='are' AND fi.path='Tag'", (sid,)).fetchall()
    by_tag = defaultdict(list)
    for resref, node, tag in rows:
        if not (tag or "").strip():
            out.append(dict(severity="error", category="area_tag", node=node, label=resref,
                            detail=f"area {resref} has an empty tag - builders report this crashing saved-character "
                                   "reloads on persistent worlds, and GetObjectByTag can't find it"))
        else:
            by_tag[tag].append(resref)
    for tag, areas in by_tag.items():
        if len(areas) > 1:
            out.append(dict(severity="warning", category="area_tag", node=f"area:{areas[0]}", label=tag,
                            detail=f"{len(areas)} areas share the tag '{tag}' ({', '.join(areas[:6])}) - "
                                   "GetObjectByTag and transitions by tag only ever find one of them",
                            places=list(areas)[:1000], place_nodes=[f"area:{a}" for a in areas][:1000]))
    return out


def include_depth(g, scripts_with_main, limit=None, inc_order=None, game_includes=()):
    """include_depth issues: an error when a script's #include nesting reaches `limit`, a warning within two of it.

    g: the dependency graph (nwn_analysis.Graph or anything with the same `fwd` map). scripts_with_main: names of the
    scripts to check (those the compiler builds on their own). limit: None = the depth compiles use
    (nwn_compile.include_depth: a pinned build/audit depth, Settings > Compiler include depth, else the compiler's 16).
    inc_order: {script name: [(line, included name)]} from the copy the compiler uses (nwn_analysis inc_children):
    the graph's include edges merge every copy's lines (a hak's, the module's, an override's), and walking those
    merged hid a real 16-deep chain behind a shadowed copy's earlier line, or invented one (a second adversarial
    pass). Scripts it doesn't list (or inc_order None) fall back to the graph's edges.
    game_includes: names of the includes read from the game's own data. A chain that is close to the limit through
    those alone (any script using the game's spell hook is 14 deep in EE) is a note: nothing in it is the builder's
    to flatten, and the game's own scripts compile with it - a premium module got a warning for every spell script.

    The nesting is walked as the compiler pastes: #includes in line order, each file pasted once per script (one
    already pasted is skipped - so a deep tail first reached at a shallow level never nests deeper; an adversarial
    pass found the longest-path count called 194 of 1,500 compilable layouts errors). A loop (a file included while
    it is still open) is cut here; the compiler stops at it with INCLUDE RECURSIVE, which include_cycle reports.
    The level reached is the number of files open at once below the script: the compiler stops at `limit` (checked:
    at 16, 15 nested files compile and 16 fail with INCLUDE TOO MANY LEVELS). Read-only; never raises on any graph."""
    if limit is None:
        import nwn_compile
        limit = nwn_compile.include_depth()
    inc = defaultdict(list)
    for src, lst in g.fwd.items():
        if src.startswith("script:"):
            for k, (dst, kind, via) in enumerate(lst):
                if kind == "include":
                    m_ = re.match(r"line (\d+)", via or "")
                    # line order is the paste order; edges without a line keep their order after those with one
                    inc[src].append(((0, int(m_.group(1)), k) if m_ else (1, 0, k), dst))
    order = {s_: [d for _key, d in sorted(v)] for s_, v in inc.items()}
    for nm_, lines_ in (inc_order or {}).items():   # the judged copy's own lines win over the merged edges
        order[f"script:{nm_}"] = [f"script:{c}" for _l, c in sorted(lines_)]
    CAP = 200     # stop at this level: far past any limit (the compiler's own maximum is 200)

    game = {f"script:{x}" for x in game_includes}

    def deepest(root):
        """(the deepest nesting level the compiler reaches pasting root's #includes - 0 = it includes nothing; how
        many of the files open at that point are not the game's own)."""
        pasted, best, own = {root}, 0, 0
        stack = [(root, iter(order.get(root, ())))]
        while stack:
            nd, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                continue
            if nxt in pasted:
                continue                             # already pasted (or open: a loop) - the compiler skips it
            pasted.add(nxt)
            if len(stack) >= best:                   # files open below the script once nxt is opened
                own_ = sum(1 for nd_, _it in stack[1:] if nd_ not in game) + (nxt not in game)
                # equally deep chains: the one with the builder's own files decides (not whichever comes first)
                own = own_ if len(stack) > best else max(own, own_)
                best = len(stack)
            if len(stack) >= CAP:
                return CAP, own
            stack.append((nxt, iter(order.get(nxt, ()))))
        return best, own
    out = []
    # a warning within two levels of the limit (14 and 15 at 16): one more nested #include or two and it stops
    # compiling. It was three quarters of the limit, which at 16 is 12 - one of the builder's own includes above the
    # game's spell includes - and a premium module got 51 scripts listed that have room to spare. Never "0 deep".
    warn_from = max(1, limit - 2) if limit > 3 else limit      # tiny limits: errors only
    for s in scripts_with_main:
        d, own = deepest(f"script:{s}")
        if d >= limit:
            shown = f"over {CAP}" if d >= CAP else str(d)
            out.append(dict(severity="error", category="include_depth", node=f"script:{s}", label=s,
                            detail=f"#include chain is {shown} deep - at or over the compiler's limit of {limit} "
                                   "(it stops with INCLUDE TOO MANY LEVELS; Settings > Compiler include depth if you "
                                   "compile with a higher one)"))
        elif d >= warn_from:
            out.append(dict(severity="warning" if own else "info", category="include_depth", node=f"script:{s}",
                            label=s, depth=d,
                            detail=f"#include chain is {d} deep (limit {limit})" + (
                                "" if own else " - all of them the game's own includes, which compile as they are: "
                                               "nothing to change")))
    near = [i for i in out if i["severity"] == "warning"]
    if len(near) > IDENTIFIER_GROUP:
        # a big package close to the limit everywhere (the PRC at the default 16: 3,375 scripts 12-15 deep) - one
        # module warning listing them, each a note, as for identifier_load; scripts at or over the limit stay errors
        for i in near:
            i["severity"] = "info"
        near.sort(key=lambda i: (-i["depth"], i["label"]))
        out.append(dict(severity="warning", category="include_depth", node="module", label="module",
                        # no count in the text: it is the finding's signature (by-design ticks, the build audit)
                        detail=f"more than {IDENTIFIER_GROUP} scripts have #include chains close to the compiler's "
                               f"limit of {limit} (each listed, the deepest first; each is also a note of its own)",
                        places=[f"{i['label']}: {i['depth']} deep" for i in near][:1000],
                        place_nodes=[i["node"] for i in near][:1000]))
    for i in out:
        i.pop("depth", None)
    return out


def identifier_load(g, sources, scripts_with_main):
    """Approximate number of names each compilable script pulls in through its includes.

    g: the dependency graph (uses its #include edges). sources: {script name: source text}. scripts_with_main: names
    to check. Counts the distinct top-level names (TOP_DECL) in the script and everything it includes, directly or
    not; an include with no source in the index adds nothing, so the count can be low. Returns identifier_load issues:
    an error at IDENTIFIER_LIMIT or more, a warning from IDENTIFIER_WARN of it (more than IDENTIFIER_GROUP such
    scripts: one module warning listing them, each a note). Read-only."""
    names = {s: set(TOP_DECL.findall(_strip_comments(src))) for s, src in sources.items()}
    inc = defaultdict(set)
    for src, lst in g.fwd.items():
        if src.startswith("script:"):
            for dst, kind, _via in lst:
                if kind == "include":
                    inc[src[7:]].add(dst[7:])
    closure_cache = {}

    def closure(s):
        """The script plus every script it includes, directly or not (cached: big libraries are shared)."""
        if s in closure_cache:
            return closure_cache[s]
        seen, todo = set(), [s]
        while todo:
            x = todo.pop()
            if x in seen:
                continue
            seen.add(x)
            todo += list(inc.get(x, ()))
        closure_cache[s] = seen
        return seen
    out = []
    for s in scripts_with_main:
        total = set()
        for x in closure(s):
            total |= names.get(x, set())
        n = len(total)
        if n >= IDENTIFIER_LIMIT:
            out.append(dict(severity="error", category="identifier_load", node=f"script:{s}", label=s,
                            detail=f"about {n:,} names come in through its includes - over the compiler's limit "
                                   f"({IDENTIFIER_LIMIT:,}); expect 'IDENTIFIER LIST FULL'"))
        elif n >= int(IDENTIFIER_LIMIT * IDENTIFIER_WARN):
            out.append(dict(severity="warning", category="identifier_load", node=f"script:{s}", label=s,
                            detail=f"about {n:,} names come in through its includes (limit {IDENTIFIER_LIMIT:,})"))
    # a big script package puts hundreds of scripts near the limit at once: one warning naming them, each script a note
    near = [i for i in out if i["severity"] == "warning"]
    if len(near) > IDENTIFIER_GROUP:
        for i in near:
            i["severity"] = "info"
        near.sort(key=lambda i: -int(re.sub(r"\D", "", i["detail"].split(" names")[0]) or 0))
        out.append(dict(severity="warning", category="identifier_load", node="module", label="module",
                        # no count in the text: the text is the finding's signature (by-design ticks, the build
                        # audit), and deleting one such script must not make it a different finding
                        detail=f"more than {IDENTIFIER_GROUP} scripts bring in close to the compiler's limit of "
                               f"{IDENTIFIER_LIMIT:,} names through their includes (each listed, the most first; "
                               "each is also a note of its own)",
                        places=[f"{i['label']}: {i['detail'].split(' names')[0]}" for i in near][:1000],
                        place_nodes=[i["node"] for i in near][:1000]))
    return out


def _strip_comments(src):
    """NWScript source without /* block */ and // line comments (so commented-out declarations are not counted).
    Simple text removal: a "//" inside a string literal also cuts the rest of that line."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def hak_size(db):
    """hak_size issues for every hak the index read: an error at 2**31 bytes (2 GiB) or more, a warning from
    1.8e9 bytes. Only the file size is read (os.path.getsize); a hak that has moved since indexing is skipped."""
    out = []
    for path, kind in db.execute("SELECT path, kind FROM sources WHERE kind='hak'"):
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        name = os.path.basename(path)
        if size >= 2 ** 31:
            out.append(dict(severity="error", category="hak_size", node=f"hak:{os.path.splitext(name)[0].lower()}", label=name,
                            detail=f"{name} is {size / 1e9:.2f} GB - over the 2 GB ERF limit; split it"))
        elif size >= 1.8e9:
            out.append(dict(severity="warning", category="hak_size", node=f"hak:{os.path.splitext(name)[0].lower()}", label=name,
                            detail=f"{name} is {size / 1e9:.2f} GB - close to the 2 GB ERF limit"))
    return out


def run_all(db, g, base_names=(), inc_order=None, game_includes=()):
    """Run every check and return their issue dicts in one list.

    db: the analysis index, sqlite3.Connection. g: the dependency graph (nwn_analysis.Graph). base_names: names
    ("resref.ext") the base game ships, when the NWN install is configured (empty otherwise). inc_order: {script
    name: [(line, included name), ...]} from the copy the compiler uses (nwn_analysis's inc_children), for
    include_depth; None = the graph's edges. Never raises: a check
    that fails becomes one info issue (category lint_failed) and the other checks still run. Read-only."""
    all_names = {f"{r}.{e}" for r, e in db.execute("SELECT resref, ext FROM files")} | set(base_names)
    srcs = {nm: s for nm, s in db.execute("SELECT name, source FROM scripts") if s}
    # scripts the compiler builds on their own: a main() or a StartingConditional() (include files have neither)
    mains = [nm for nm, m, sc in db.execute("SELECT name, has_main, has_sc FROM scripts") if m or sc]
    out = []
    for fn in (lambda: resref_case(db), lambda: portraits(db, all_names), lambda: area_tags(db),
               lambda: include_depth(g, mains, inc_order=inc_order, game_includes=game_includes),
               lambda: identifier_load(g, srcs, mains),
               lambda: hak_size(db)):
        try:
            out += fn()
        except Exception as ex:  # noqa - a lint must never stop the analysis
            out.append(dict(severity="info", category="lint_failed", node="module", label="lint", detail=str(ex)))
    return out
