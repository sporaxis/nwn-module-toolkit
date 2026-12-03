"""
nwn_audit.py - deterministic audit & validation of a clean build against the original.

Why this exists
---------------
A clean build (nwn_build.py) removes, merges, re-points and recompiles things. Before anyone uses it, this module
proves - by re-analysing the clean module from scratch and comparing it with the original analysis - that only the
logged changes happened and nothing in use was lost. It does not trust the build's own log: the log is only used
to tell expected differences from unexpected ones.

Every check is evidence-based and repeatable. Verdict: PASS, PASS WITH WARNINGS, or FAIL.

What each check proves (id: FAIL / WARN conditions)
    parse          every file of the clean module (and its haks) parses; a new parse error FAILs, an error the
                   original already had WARNs
    mod            the packed .mod holds exactly the files of the clean folder, byte for byte (read back and hashed)
    removals       the module's file list lost exactly the approved files and gained nothing except files added in
                   the editor and newly compiled .ncs
    modified       every file whose bytes changed was edited in the editor, recompiled, or rewritten by the build -
                   and for rewritten GFF files every changed field equals a logged change
    blueprint_changes  (only when the build applied bulk changes) each changed blueprint in the clean module holds
                   its new value; placed copies that followed are covered by "modified" and "placements"
    locstring_fix  (only when the build applied the localised-text fix) each changed text field kept its talk-table
                   number, lost only its text in that table's language, and that text was the talk-table line (re-read
                   from the talk tables the analysis used; WARN when they can't be read)
    palette_moves  (only when the build applied palette moves) each moved blueprint in the clean module holds its new
                   palette number, and where the build moved its palette-file entry, the file lists it there
    edits_compiled edited/new scripts have a fresh .ncs (WARN only: the old compiled code would run)
    include_users  every script that includes an edited include was recompiled (FAIL otherwise)
    references     no new error-level issue (broken reference, validation error) compared with the original; new
                   warnings WARN. Renamed haks are mapped back to their old names before comparing
    areas          every kept area keeps its object counts and its place in the module's area list
    placements     every placed object keeps its area, tag and x/y position (changes in areas you edited WARN)
    quests         journal categories and their entry IDs are unchanged
    conversations  every kept conversation has the same numbers of entries, replies and starting points
    in_use         everything reachable from the module before is still present and reachable (with lean haks:
                   reachable through the lean haks; a hak the build left alone is read from its own folder)
    lean_haks      with lean haks, every 2da cell is identical to the original's
    dangling       nothing in use still refers to a removed resource
    compile        every script compiles with the official compiler; only failures the original did not have FAIL.
                   SKIPPED when the compiler isn't installed - never a clean PASS then

Reads: the original analysis folder, the build folder (changes.json, the clean folder, the .mod, haks/), the
original module (read only, for field comparison and compiling). Writes: <build>/<name>_analysis/ (a full analysis
of the clean module), audit.json and audit.md in the build folder. Never changes the clean module or the original.
The compiler always works on temporary copies of the scripts (nwn_compile).

Limits: the conversation check compares counts, not text; "references" compares issue signatures, so a new problem
whose signature matches an existing one is not reported again.

    python nwn_audit.py <original analysis folder> <build folder> <clean module name>
                        [--compiler PATH] [--nwn-root PATH] [--nwn-user PATH]
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sqlite3
import re
import sys
import time
from collections import defaultdict, deque  # noqa

import nwnlib as n
import nwn_analysis
import nwn_compile
import nwn_index
import nwn_sheets


def _db(path):
    """Open an analysis folder's index.sqlite (the audit only runs SELECTs on it)."""
    return sqlite3.connect(os.path.join(path, "index.sqlite"))


def _module_files(db):
    """{relpath: sha256} of the module's own files (not haks or override)."""
    return {r[0]: r[1] for r in db.execute(
        "SELECT f.relpath, f.sha256 FROM files f JOIN sources s ON s.id=f.source_id WHERE s.kind='module'")}


def _override_only_nodes(db, og):
    """Graph nodes the clean module's re-index (which never reads override folders) cannot have: nodes whose every file
    in this index comes from an override folder (the builder's own or a copy of a server's), and nodes that are no
    file at all - a tag, a variable, an object placed in an area - that only override copies refer to (every edge
    into them is in og.override_pairs; a third adversarial test, 2026-10-30: an NPC the server's copy of an area adds
    is the commonest override shape). Read-only."""
    kinds = {}
    for node, kind in db.execute("SELECT f.node, s.kind FROM files f JOIN sources s ON s.id=f.source_id "
                                 "WHERE f.node IS NOT NULL"):
        kinds.setdefault(node, set()).add(kind)
    only = {nd for nd, ks in kinds.items() if ks == {"override"}}
    if og.override_pairs:
        for nd in og.nodes:
            if nd not in kinds and nd != "module":
                into = og.rev.get(nd, [])
                if into and all((src, nd) in og.override_pairs for src, _k, _v in into):
                    only.add(nd)
    return only


def _reach_as_clean(og, roots, avoid, no_game=False):
    """The original's reach from `roots` as the clean module's re-index (which never reads override folders) can see
    it: nodes in `avoid` (override-only, _override_only_nodes) are reached but not walked through, and a reference
    that only override copies made (og.override_pairs: the index attributes every reference to the copy it was read
    from) is not followed from any node - the index joins every copy of a file into one node, so an item the server's
    loose copy of a table lists, but the module's copy doesn't, is in use only through the override (a reviewer's
    probe, 2026-10-30). Judged from the original alone: an earlier version filtered by the CLEAN graph's edges, which
    let an edit that drops a reference from such a file pass as "in use only through override", and a later one
    filtered file nodes only, failing honest builds on tags, variables and placed objects (adversarial tests,
    2026-10-30). Read-only."""
    seen = set(roots)
    q = deque(roots)
    pairs = og.override_pairs
    while q:
        cur = q.popleft()
        if (cur.startswith("file:") and cur.endswith(".itp")) or cur in avoid:
            continue        # palettes list every blueprint - not a use; override-only: reached, not passed
        for dst, _kind, via in og.fwd.get(cur, []):
            if no_game and "(the game's " in (via or ""):
                continue    # read from the game's data (nwn_index.follow_base_includes), which the clean index lacks
            if dst not in seen and (cur, dst) not in pairs:
                seen.add(dst); q.append(dst)
    return seen


def _player_2da_cells(db):
    """{(table, row, column): value} of the copy of each 2da a player's game loads: the winning hak or module copy
    (nwnlib.source_rank), whole. A copy in the builder's override folder is left out - players don't have it, and
    the clean module's re-index never reads it."""
    best = {}
    for name, sid, kind, prio in db.execute("SELECT DISTINCT t.name, s.id, s.kind, s.priority FROM twoda t JOIN files f "
                                            "ON f.id=t.file_id JOIN sources s ON s.id=f.source_id WHERE s.kind != 'override'"):
        r = (n.source_rank(kind, prio), sid)
        if name not in best or r < best[name]:
            best[name] = r
    return {(t, row, col): v for t, row, col, v, sid in db.execute(
        "SELECT t.name, t.row, t.col, t.value, f.source_id FROM twoda t JOIN files f ON f.id=t.file_id")
            if t in best and best[t][1] == sid}


def _counts_sentence(counts):
    """{'error': 5, 'warning': 7, 'info': 8} -> "5 errors, 7 warnings, 8 info" (none -> "none")."""
    words = {"error": ("error", "errors"), "warning": ("warning", "warnings"), "info": ("info", "info")}
    parts = [f"{counts[k]} {words.get(k, (k, k))[counts[k] != 1]}" for k in ("error", "warning", "info") if counts.get(k)]
    parts += [f"{v} {k}" for k, v in counts.items() if k not in words and v]
    return ", ".join(parts) or "none"


def _logval(v):
    """A field value as the change log writes it (localised texts as their text form)."""
    return str(v) if isinstance(v, n.LocString) else v


def _palette_listing(root):
    """{resref: ID of the category that lists it} for a parsed palette file (None -> {})."""
    found = {}

    def walk(s, cid):
        for f in s.fields.values():
            if f.type == n.LIST:
                for c in f.value:
                    rr = (c.get("RESREF") or "").lower()
                    if rr:
                        found.setdefault(rr, cid)
                    else:
                        walk(c, c.get("ID"))
    if root is not None:
        walk(root, None)
    return found


# issue categories compared by (category, node) only in the "references" check: their wording changed between
# versions (1.5.9 says where it looked for the talk table), and an original analysed by an older version must not make
# the same finding look new
WORDING_ONLY = {"tlk_not_found", "tlk_inside_module"}
# categories whose detail starts with a count ("12 text field(s)", "3 portrait row(s)"): new only when the count grew -
# fewer is the build working, and an original analysed by an older version counted more (1.5.10 leaves the game's
# own portrait rows out), so a smaller count must not look new while a larger one (an edit adding rows) still does
# identifier_load: a script's own count ("about 15,100 names"); a build that deletes scripts can turn a group of notes
# back into warnings (25 or fewer near the limit), which is the same finding with no more names - not new
# categories whose detail may end ". Found elsewhere: ..." (nwn_analysis.add_found_elsewhere, missing blueprints)
ELSEWHERE_CATS = {"missing_script", "missing_include", "missing_conversation", "missing_blueprint",
                  "blueprint_not_in_module"}
COUNTED = {"locstring_both": r"(\d+) text field", "portrait_files": r"(\d+) portrait row",
           # rows whose pictures exist only with an underscore: fixing one row must not make the rest "new"
           "portrait_underscore": r"(\d+) portrait row",
           "identifier_load": r"about ([\d,]+) names",
           # include_depth groups too (more than 25 close to the limit: notes under one warning): a script's own depth
           # decides, so a build deleting a few scripts doesn't make the rest "new" warnings, and a deeper chain does
           "include_depth": r"chain is (?:over )?(\d+) deep"}


def _check_log_shape(changes):
    """Refuse a change log whose shape isn't the one nwn_build writes (a hand-edited or damaged changes.json): a clear
    ValueError, never a PASS and never a stray TypeError half-way through the checks. Checks the lists the audit
    walks: their type and that each entry has the keys it reads."""
    def lst(key, of=None, keys=()):
        v = changes.get(key, [])
        if not isinstance(v, list):
            raise ValueError(f"the build's change log is damaged: '{key}' is not a list - build again")
        for e in v:
            if of is not None and not isinstance(e, of):
                raise ValueError(f"the build's change log is damaged: an entry of '{key}' is {type(e).__name__} - "
                                 "build again")
            if keys and not all(k in e for k in keys):
                raise ValueError(f"the build's change log is damaged: an entry of '{key}' lacks "
                                 f"{', '.join(k for k in keys if k not in e)} - build again")
    if not isinstance(changes, dict):
        raise ValueError("the build's change log is damaged (not a JSON object) - build again")
    for key in ("edited", "added", "rewritten", "compiled"):
        lst(key, str)
    lst("deleted", dict, ("file", "node"))
    lst("field_changes", dict, ("file", "field", "new"))
    lst("blueprint_changes", dict, ("type", "resref", "field", "to"))
    lst("palette_moves", dict, ("type", "resref"))


def audit(orig_dir, build_dir, name, compiler=None, nwn_root=None, nwn_user=None, dirs=(), verbose=True):
    """Audit the clean build at the original analysis's include depth (see _audit for the arguments and the result).

    The compiles and the include checks on both sides run at the depth the ORIGINAL was analysed with (its report's
    include_depth_limit), pinned for this thread whatever the environment, Settings or --max-include-depth say:
    judging the clean module at a higher limit passed a build whose include chain fails at the original's (an
    adversarial pass). Raises ValueError, with a sentence to show, when the original predates these rules (Analyse
    it again) or the build recorded a different depth than the original's."""
    import nwn_compile

    def load(path):
        """A JSON object from path, or None when it is missing, not JSON or not an object (never raises)."""
        try:
            with open(path, encoding="utf-8") as fh:
                v = json.load(fh)
            return v if isinstance(v, dict) else None
        except (OSError, ValueError, RecursionError):
            return None
    orep = load(os.path.join(orig_dir, "report.json"))
    if orep is None:
        raise ValueError("the original analysis's report.json can't be read (missing or damaged): analyse the original "
                         "again, then build and audit. Nothing was checked.")
    rules = orep.get("library_include_rules")
    limit = nwn_compile.parse_depth(orep.get("include_depth_limit"))
    if not isinstance(rules, int) or isinstance(rules, bool) or rules < 4 or not limit:
        raise ValueError("the original analysis has no usable include depth (made by an older version of the "
                         "toolkit, or its report was changed): analyse the original again, then build and audit. "
                         "Nothing was checked.")
    ch = load(os.path.join(build_dir, "changes.json")) or {}
    # a build that recorded no depth was made before the setting existed, so it compiled at the compiler's default
    # (16): an absent or null value must not skip the comparison (a second adversarial pass re-audited such a build
    # against an original analysed again at 32 and passed a script that never compiled)
    raw = ch.get("include_depth")
    built_at = nwn_compile.DEFAULT_DEPTH if raw is None else nwn_compile.parse_depth(raw)
    if built_at != limit:
        raise ValueError(f"the build compiled at include depth {raw if raw is not None else nwn_compile.DEFAULT_DEPTH}, "
                         f"but the original was analysed at {limit}: build again (after Analyse again if you changed "
                         "Settings > Compiler include depth). Nothing was checked.")
    with nwn_compile.pinned_depth(limit):
        return _audit(orig_dir, build_dir, name, compiler, nwn_root, nwn_user, dirs, verbose)


def _audit(orig_dir, build_dir, name, compiler=None, nwn_root=None, nwn_user=None, dirs=(), verbose=True):
    """Audit the clean build <build_dir>/<name> against the original analysis and write audit.json / audit.md.

    orig_dir: the ORIGINAL module's analysis folder. build_dir: the build folder (holds changes.json, <name>/ and
    <name>.mod). name: the clean module's name.
    compiler: path of nwn_script_comp (None = look in the usual places). dirs: extra include folders for it.
    nwn_root / nwn_user: game install / user folder for the clean module's analysis and the compiler. None (the
    default) = the values the original analysis recorded (see the comment there).
    Returns dict(verdict, checks[{id, title, status, evidence, explain}], when, original, clean, mod, summary, git).
    Writes only inside build_dir (the clean module's analysis and the reports); never changes the clean module
    or the original. Each check is described in the module docstring."""
    t0 = time.time()
    clean_folder = os.path.join(build_dir, name)
    clean_dir = os.path.join(build_dir, f"{name}_analysis")
    changes = json.load(open(os.path.join(build_dir, "changes.json"), encoding="utf-8"))
    _check_log_shape(changes)
    with contextlib.closing(_db(orig_dir)) as odb0:      # closed at once: an open handle locks the file on Windows
        ometa = dict(odb0.execute("SELECT key, value FROM meta").fetchall())
    # the clean module is analysed with the original's haks, swapped for the haks the build actually points at:
    # Hak-editor rebuilds first, then lean haks - so the checks below test the haks a player would really load
    haks = json.loads(ometa.get("haks") or "[]")
    ed = {k.lower(): v for k, v in (changes.get("editor_haks") or {}).items()}
    if ed:                                   # haks your module.ifo edit points at instead (Hak-editor rebuilds)
        haks = [ed.get(os.path.splitext(os.path.basename(os.path.normpath(h)))[0].lower(), h) for h in haks]
    lean_dir = os.path.join(build_dir, "haks")
    if changes.get("lean_haks") and os.path.isdir(lean_dir):
        lean = []
        by_name = {k.lower(): v for k, v in changes["lean_haks"].items()}
        for h in haks:
            nm = os.path.splitext(os.path.basename(os.path.normpath(h)))[0]
            info = by_name.get(nm.lower()) or {}
            if info.get("unchanged"):
                # nothing to drop, so the build left this hak alone: the clean module loads the original, from where
                # it is (the user's hak folder), under its own name
                lean.append(h)
                continue
            lp = info.get("file") or os.path.join(lean_dir, f"{nm}.hak")   # new name (or an older build's)
            lean.append(lp if lp and os.path.isfile(lp) else h)
        haks = lean  # the audit's reference checks now prove the lean haks are sufficient
    # by default the clean module is checked with the SAME game folder the original was analysed with - otherwise every
    # base-game resource would look new (or newly missing) just because the setting changed. A folder given by the
    # caller (--nwn-root / --nwn-user, or the dashboard's settings) is used as given
    nwn_root = nwn_root or ometa.get("nwn_root") or None
    nwn_user = nwn_user or ometa.get("nwn_user") or None
    # a full, independent analysis of the clean module into <build>/<name>_analysis (nothing from the build reused).
    # overrides=[]: the builder's own override folder is left out - players don't have it, so a check that passes
    # only because a file sits there (a 2da or texture a lean hak dropped) would hide a broken build
    nwn_index.run_index(clean_folder, haks=haks, overrides=[], tlk=ometa.get("tlk") or None, out=clean_dir,
                        write_json=False, verbose=False, nwn_root=nwn_root, nwn_user=nwn_user,
                        module_format=ometa.get("module_format"))
    nwn_analysis.run_analysis(clean_dir, verbose=False)
    import nwn_progress
    nwn_progress.emit(phase="checks", stage="comparing the clean module with the original")
    o_rep = json.load(open(os.path.join(orig_dir, "report.json"), encoding="utf-8"))
    c_rep = json.load(open(os.path.join(clean_dir, "report.json"), encoding="utf-8"))
    odb, cdb = _db(orig_dir), _db(clean_dir)
    checks = []

    def check(cid, title, status, evidence, explain):
        """Record one check result; evidence is capped at 200 lines."""
        checks.append(dict(id=cid, title=title, status=status, evidence=evidence[:200], explain=explain))

    deleted_files = {d["file"] for d in changes["deleted"]}
    removed_nodes = {d["node"] for d in changes["deleted"]}

    # 1 parse - proves every file (module and haks) re-reads; only errors the original did not have FAIL
    o_err = {r[0] for r in odb.execute("SELECT relpath FROM files WHERE status='error'")}
    c_err = [r[0] for r in cdb.execute("SELECT relpath FROM files WHERE status='error'")]
    new_err = [f for f in c_err if f not in o_err]
    check("parse", "Every file in the clean module can be read",
          "FAIL" if new_err else ("WARN" if c_err else "PASS"),
          [f"new parse error: {f}" for f in new_err] + [f"pre-existing parse error: {f}" for f in c_err if f in o_err],
          "Each GFF/2DA/script file was re-read by the parser.")

    # 2 .mod integrity - proves the packed .mod is exactly the clean folder: same file names, same SHA-256 per file
    mod = changes.get("mod_file")
    if mod and os.path.exists(mod):
        erf = n.Erf(mod)
        ev = []
        folder = {}
        for root, dirs_, fs in os.walk(clean_folder):
            dirs_[:] = [d_ for d_ in dirs_ if not d_.startswith(".")]     # skip .git (in-place edit prunes os.walk)
            for fn in fs:
                p = os.path.join(root, fn)
                ext_ = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
                if fn.startswith(".") or ext_ not in n.EXT_TO_RESTYPE:
                    continue  # non-game files are not packed (listed in the change log)
                folder[fn.lower()] = p  # ERF entries have no folders
        names = {e.filename for e in erf.entries}
        for fn in sorted(set(folder) - names):
            ev.append(f"in folder but not in .mod: {fn}")
        for fn in sorted(names - set(folder)):
            ev.append(f"in .mod but not in folder: {fn}")
        for e in erf.entries:
            if e.filename in folder:
                if hashlib.sha256(erf.read(e)).hexdigest() != hashlib.sha256(open(folder[e.filename], "rb").read()).hexdigest():
                    ev.append(f"content differs: {e.filename}")
        check("mod", ".mod file matches the clean folder byte-for-byte", "FAIL" if ev else "PASS",
              ev or [f"{len(erf.entries)} resources verified"], "The packed .mod was read back and hashed.")
    else:
        check("mod", ".mod file matches the clean folder byte-for-byte", "FAIL",
              ["no .mod written: " + "; ".join(w for w in changes.get("warnings", []) if "mod" in w.lower())[:300]],
              "The build could not pack a .mod - fix the listed names/files and rebuild.")

    # 3 removal accounting - proves the file list changed only as approved: every missing file is in the change log's
    # deletions, every logged deletion is really gone, and no file appeared that the log doesn't explain
    ofiles, cfiles = _module_files(odb), _module_files(cdb)
    missing = set(ofiles) - set(cfiles)
    unexpected_missing = sorted(missing - deleted_files)
    not_removed = sorted(deleted_files - missing)
    compiled_new = {f"{nm}.ncs" for nm in changes.get("compiled", [])}
    added = sorted(set(cfiles) - set(ofiles) - {a.lower() for a in changes.get("added", [])} - compiled_new)
    ev = [f"removed without approval: {f}" for f in unexpected_missing] + \
         [f"approved for removal but still present: {f}" for f in not_removed] + [f"unexpected new file: {f}" for f in added]
    check("removals", "Only the approved files were removed, nothing added", "FAIL" if ev else "PASS",
          ev or [f"{len(missing)} files removed, all on the approved list"], "Original vs clean file lists compared.")

    # 4 modified files - every changed FIELD must be a logged change. Files are compared by SHA-256 first; only
    # files whose bytes differ are opened and compared field by field (leaf path -> (type, value))
    changed = sorted(f for f in set(ofiles) & set(cfiles) if ofiles[f] != cfiles[f])
    import nwn_bpchanges
    # bulk blueprint changes that set a localised text (name, description...): (blueprint type, resref, field label)
    # -> the value they set. Only these may explain a changed localised text logged "(Blueprints page)": on that
    # blueprint's own top-level field, or on a placed copy of it, with exactly that value. A log entry counts only
    # when the owner's waiting change (<analysis>/blueprint_changes.json, the Blueprints page's file) says the same -
    # the log alone explains nothing (three adversarial probes).
    waiting = nwn_bpchanges.load_changes(orig_dir)
    bc_text = {}
    for c in changes.get("blueprint_changes") or []:
        try:
            if c.get("status") != "changed" or c.get("field") not in nwn_bpchanges.TEXT_FIELDS:
                continue
            ext, rr = str(c["type"]), str(c["resref"]).lower()
            w_ = (waiting.get(ext) or {}).get(rr, {}).get(c["field"])
            if not isinstance(w_, dict) or w_.get("to") != c["to"]:
                continue                 # not a waiting change of the owner's: explains nothing (4c fails it)
            bc_text[(ext, rr, nwn_bpchanges.FIELDS[ext][c["field"]])] = nwn_bpchanges.new_value(c["field"], c["to"])
        except (AttributeError, KeyError, ValueError, TypeError):
            continue
    # merges of this build (removed duplicate -> keeper), from the ORIGINAL analysis' duplicate groups and the files
    # the removals check proves gone: a placed copy of a merged-away blueprint is re-pointed to the keeper and then
    # follows the keeper's bulk change
    merged_nodes = {d.get("node") for d in changes.get("deleted") or [] if isinstance(d, dict)
                    and d.get("status") == "merged"}
    merge_to = {}
    for g in o_rep.get("duplicates") or []:
        for m_ in g.get("members") or []:
            if m_.get("node") in merged_nodes and str(g.get("keeper", "")).startswith("bp:"):
                merge_to[m_["node"][3:].rsplit(".", 1)[0].lower()] = g["keeper"][3:].rsplit(".", 1)[0].lower()

    def owner_ext(f, parent):
        """The blueprint type a struct at path `parent` of file f is a copy of: the file's own type at the top
        level, an item in an ItemList / Equip_ItemList, a creature in an encounter's CreatureList, or the type of
        an area's object list ("Creature List[0]" -> utc). None when it can't be told (then nothing is explained)."""
        if not parent:
            return f.rsplit(".", 1)[-1].lower()
        last = re.sub(r"\[\d+\]$", "", parent.rsplit("/", 1)[-1])
        if last in ("ItemList", "Equip_ItemList"):
            return "uti"
        if last == "CreatureList":
            return "utc"
        cls = nwn_index.GIT_LIST_CLASS.get(last)
        return cls[1] if cls else None

    def bc_explains(f, p_, ol, cl):
        """True when a waiting bulk text change sets leaf p_ of file f to the value the clean copy holds. The owner
        of a placed copy is read from the ORIGINAL (baseline) file: a TemplateResRef the build changed counts only
        when it is a merge of this build (a forged one would carry approved text to another object)."""
        label = p_.rsplit("/", 1)[-1]
        parent = p_[:-len(label)].rstrip("/")
        if parent:
            was = str(ol.get(f"{parent}/TemplateResRef", (None, ""))[1] or "").lower()
            now = str(cl.get(f"{parent}/TemplateResRef", (None, ""))[1] or "").lower()
            owner = now if now == was or merge_to.get(was) == now else None
        else:
            owner = os.path.splitext(os.path.basename(f))[0].lower()
        want = bc_text.get((owner_ext(f, parent), owner, label)) if owner else None
        return want is not None and cl.get(p_, (None, None))[1] == want
    logged = defaultdict(dict)
    for c in changes["field_changes"]:
        logged[c["file"]][c["field"]] = c
    ev = []
    o_src = odb.execute("SELECT path FROM sources WHERE kind='module'").fetchone()[0]
    o_erf = None if os.path.isdir(o_src) else n.Erf(o_src)
    o_entries = {e.filename: e for e in o_erf.entries} if o_erf else {}
    edited = {e.lower() for e in changes.get("edited", [])}
    rewritten = set(changes["rewritten"])
    for f in changed:
        if f.lower() in compiled_new:
            continue  # recompiled by the build - listed in the change log
        ext = f.rsplit(".", 1)[-1].lower()
        cb = open(os.path.join(clean_folder, f), "rb").read()
        if f.lower() in edited:
            # edited in the editor: the editor's copy (<analysis>/edits/) is the baseline, never trusted by name
            # alone - a file the log calls edited must have that copy, and differ from it only by logged changes
            ep = os.path.join(orig_dir, "edits", os.path.basename(f).lower())
            if not os.path.isfile(ep):
                ev.append(f"{f}: the change log calls it edited, but there is no edited copy in edits/ (discarded after "
                          "the build? then build again)"); continue
            ob = open(ep, "rb").read()
            if ob == cb:
                continue
            if ext not in n.GFF_EXTENSIONS or f not in rewritten:
                ev.append(f"{f}: differs from your edited copy"); continue
        else:
            if f not in rewritten:
                ev.append(f"changed without a logged reason: {f}"); continue
            if ext not in n.GFF_EXTENSIONS:
                ev.append(f"non-GFF file changed: {f}"); continue
            ob = o_erf.read(o_entries[f]) if o_erf else open(os.path.join(o_src, f), "rb").read()
        ol = {p_: (t, v) for p_, lab, t, v, _ in n.iter_gff_leaves(n.read_gff(ob))}
        cl = {p_: (t, v) for p_, lab, t, v, _ in n.iter_gff_leaves(n.read_gff(cb))}
        if ext == "itp":  # palette: only logged entries may disappear, nothing may change or appear
            removed = {c["old"] for c in logged[f].values()}
            ovals = sorted(str(v[1]).lower() for v in ol.values())
            cvals = sorted(str(v[1]).lower() for v in cl.values())
            extra = [v for v in cvals if v not in ovals]
            gone_rr = {str(v[1]).lower() for p_, v in ol.items() if p_.endswith("RESREF")} - \
                      {str(v[1]).lower() for p_, v in cl.items() if p_.endswith("RESREF")}
            if extra or not gone_rr <= {str(r).lower() for r in removed}:
                ev.append(f"{f}: palette changed beyond the logged removals")
            continue
        for p_ in sorted(set(ol) | set(cl)):
            if ol.get(p_) != cl.get(p_):
                lg = logged[f].get(p_)
                # a localised text may change only by a bulk blueprint change or the localised-text fix, which
                # locstring_fix below re-proves - judged by the field's own type, never by what the log says about it
                if (ol.get(p_) or cl.get(p_))[0] == n.CEXOLOCSTRING and lg and lg.get("strref") is None \
                        and not ("(Blueprints page)" in (lg.get("why") or "") and bc_explains(f, p_, ol, cl)):
                    ev.append(f"{f}: localised text {p_} changed by something other than a blueprint change or the "
                              "localised-text fix")
                    break
                # the field must be logged AND hold the logged new value (resrefs compare case-insensitively)
                if not lg or str(cl.get(p_, (0, None))[1]).lower() != str(lg["new"]).lower():
                    ev.append(f"{f}: field {p_} changed but not logged ({ol.get(p_, (0, None))[1]!r} -> "
                              f"{cl.get(p_, (0, None))[1]!r})")
                    break                   # one unlogged field is enough to fail this file
    check("modified", "Every changed field is exactly a logged change", "FAIL" if ev else "PASS",
          ev or [f"{len(changed)} file(s) changed; every changed field matches the change log "
                 f"({len(changes['field_changes'])} field edits)"],
          "Changed files are compared field by field with the original.")

    # 4b palette moves (Blueprints page) - proves each applied move landed: the blueprint holds its new number, and
    # an entry the build moved is listed under the category with that number. "modified" above already proved
    # nothing else changed in those files.
    applied = [m for m in changes.get("palette_moves") or [] if m.get("status") == "moved"]
    if changes.get("palette_moves"):
        ev, by_name = [], {os.path.basename(f).lower(): f for f in cfiles}
        import nwn_palette

        def clean_gff(fn):
            rel = by_name.get(fn.lower())
            return n.read_gff_file(os.path.join(clean_folder, rel)) if rel else None
        listed = {}                            # ext -> {resref: ID of the category listing it}, read once per type
        for m in applied:
            ext, rr, to = m["type"], m["resref"], m["to"]
            try:
                bp = clean_gff(f"{rr}.{ext}")
                have = bp.get(nwn_palette.PALETTE_FIELD[ext]) if bp is not None else None
                if have != to:
                    ev.append(f"{rr}.{ext}: palette number is {have!r}, the change log says {to}")
                if m.get("entry_moved"):
                    if ext not in listed:
                        listed[ext] = _palette_listing(clean_gff(nwn_palette.TYPES[ext][0] + "palcus.itp"))
                    if listed[ext].get(rr) != to:
                        ev.append(f"{rr}.{ext}: the palette file lists it under category {listed[ext].get(rr)!r}, "
                                  f"not {to}")
            except (OSError, n.GffError) as ex:
                ev.append(f"{rr}.{ext}: could not be read ({ex})")
        skipped = len(changes["palette_moves"]) - len(applied)
        check("palette_moves", "Palette moves landed where the change log says", "FAIL" if ev else "PASS",
              ev or [f"{len(applied)} blueprint(s) moved to their new palette category" +
                     (f"; {skipped} skipped (see the change log)" if skipped else "")],
              "Each moved blueprint in the clean module holds its new palette number, and the palette file lists it "
              "under that category.")

    # 4c bulk blueprint changes (Blueprints page) - proves each applied change is in the clean blueprint
    if changes.get("blueprint_changes"):
        import nwn_bpchanges
        ev, done = [], [c for c in changes["blueprint_changes"] if isinstance(c, dict) and c.get("status") == "changed"]
        for c in done:
            w_ = ((waiting.get(str(c.get("type"))) or {}).get(str(c.get("resref", "")).lower()) or {}).get(c.get("field"))
            if not isinstance(w_, dict) or w_.get("to") != c.get("to"):
                ev.append(f"{c.get('resref')}.{c.get('type')}: {c.get('field')} -> {c.get('to')!r} is not a waiting "
                          "change on the Blueprints page (undone after the build? then build again)")
        by_name = {os.path.basename(f).lower(): f for f in cfiles}
        roots = {}
        for c in done:
            fn = f"{c['resref']}.{c['type']}"
            try:
                if fn not in roots:
                    rel = by_name.get(fn)
                    roots[fn] = n.read_gff_file(os.path.join(clean_folder, rel)) if rel else None
                bp = roots[fn]
                label = nwn_bpchanges.FIELDS[c["type"]][c["field"]]
                have = bp.get(label) if bp is not None else None
                want = nwn_bpchanges.new_value(c["field"], c["to"])
                if have != want:
                    ev.append(f"{fn}: {c['field']} is {_logval(have)!r}, the change log says {c['to']!r}")
            except (OSError, n.GffError, KeyError, ValueError) as ex:
                ev.append(f"{fn}: could not be checked ({ex})")
        skipped = len(changes["blueprint_changes"]) - len(done)
        check("blueprint_changes", "Bulk blueprint changes landed where the change log says", "FAIL" if ev else "PASS",
              ev or [f"{len(done)} field change(s) in {len({(c['type'], c['resref']) for c in done})} blueprint(s), "
                     f"{sum(c.get('placed', 0) for c in done)} placed cop(ies) followed" +
                     (f"; {skipped} skipped (see the change log)" if skipped else "")],
              "Each changed blueprint in the clean module holds its new value; placed copies that followed are logged "
              "changes, checked field by field above.")

    # 4d localised-text fix (plan "locstring_fix") - "modified" proved each changed field holds the logged new value;
    # this proves the change itself obeys the rule: same number, only the talk table's language removed, and what
    # was removed is that talk-table line (re-read here, not taken from the log)
    lfix = [c for c in changes["field_changes"] if c.get("strref") is not None]
    if changes.get("locstring_fix") is not None:
        ev, warn = [], []
        tl = None
        # the fix only ever touches base-game numbers (dialog.tlk): the game's own table, from the original
        # analysis or else the one the clean analysis just used (same game folder). Without it nothing can be proven,
        # and a check that can't prove a removed text was the line must not pass it (an adversarial probe)
        cmeta = dict(cdb.execute("SELECT key, value FROM meta").fetchall())
        for cand in (ometa.get("tlk_base"), cmeta.get("tlk_base")):
            try:
                if cand and os.path.isfile(cand):
                    tl = n.TlkSet(n.Tlk(cand), None)
                    break
            except (OSError, ValueError):
                continue
        if lfix and tl is None:
            ev.append("the game's talk table (dialog.tlk) can't be read now, so the removed texts can't be proven to "
                      "be its lines - set the NWN install folder in Settings and build again")
        if changes["locstring_fix"].get("fields") != len(lfix):
            ev.append(f"the change log counts {changes['locstring_fix'].get('fields')} removed text(s) but lists "
                      f"{len(lfix)}")

        def before_after(f):
            """(original leaves, clean leaves) of one file; the original is the editor's copy when it was edited."""
            if f.lower() in edited:
                ob_ = open(os.path.join(orig_dir, "edits", os.path.basename(f).lower()), "rb").read()
            else:
                ob_ = o_erf.read(o_entries[f]) if o_erf else open(os.path.join(o_src, f), "rb").read()
            cb_ = open(os.path.join(clean_folder, f), "rb").read()
            return ({p_: (t, v) for p_, _l, t, v, _ in n.iter_gff_leaves(n.read_gff(ob_))},
                    {p_: (t, v) for p_, _l, t, v, _ in n.iter_gff_leaves(n.read_gff(cb_))})
        cache = {}
        for c in lfix:
            f, p_ = c["file"], c["field"]
            try:
                if f not in cache:
                    cache[f] = before_after(f)
                ol, cl = cache[f]
                o, cv = ol.get(p_, (None, None))[1], cl.get(p_, (None, None))[1]
                if not isinstance(o, n.LocString) or not isinstance(cv, n.LocString):
                    ev.append(f"{f}: {p_} is not a localised text in both copies"); continue
                lang = int(c.get("language", 0))
                gone = {k: t for k, t in o.entries.items() if k // 2 == lang}
                kept = {k: t for k, t in o.entries.items() if k // 2 != lang}
                if o.strref >= n.CUSTOM_TLK_BIT:
                    ev.append(f"{f}: {p_} uses the custom talk table - the fix never removes those texts")
                elif cv.strref != o.strref or o.strref != c["strref"]:
                    ev.append(f"{f}: {p_} talk-table number changed or misrecorded ({o.strref!r} -> {cv.strref!r}, "
                              f"logged {c['strref']!r})")
                elif cv.entries != kept or not gone:
                    ev.append(f"{f}: {p_} lost more than its text in language {lang}, or nothing")
                elif tl is not None:
                    line = tl.get(o.strref)
                    table = tl.base
                    if (getattr(table, "language", 0) or 0) != lang or tl.status(o.strref) != "ok":
                        ev.append(f"{f}: {p_} - the talk table's language or line doesn't match the change log")
                    elif any(nwn_index._plain(t) != nwn_index._plain(line) for t in gone.values() if t):
                        ev.append(f"{f}: {p_} - the removed text is not the talk-table line #{o.strref}")
            except (OSError, KeyError, ValueError, TypeError, n.GffError) as ex:
                ev.append(f"{f}: {p_} could not be checked ({ex!r})")
        check("locstring_fix", "Removed localised texts only repeated their talk-table line",
              "FAIL" if ev else ("WARN" if warn else "PASS"),
              ev or warn or [f"{len(lfix)} text field(s) in {len({c['file'] for c in lfix})} file(s): number kept, "
                             "only the repeated text removed"],
              "Each changed text field is compared with the original: same talk-table number, only the entries in "
              "the talk table's language removed, and those equal the talk-table line read again now.")
    elif lfix:
        check("locstring_fix", "Removed localised texts only repeated their talk-table line", "FAIL",
              [f"{len(lfix)} localised-text change(s) logged, but the build says the fix was not run"],
              "The change log and the build's settings disagree.")
    if o_erf:
        o_erf.close()        # an open handle locks the original .mod on Windows

    # 5 references - proves the clean module has no NEW issue (broken reference, validation error) compared with the
    # original. Issues are compared by signature (category, node, detail). A rebuilt hak's new name in a detail is
    # mapped back to the old name (back: new name -> old name), or every issue naming that hak would look new
    back = {v.lower(): k.lower() for k, v in (changes.get("renamed_haks") or {}).items()}
    back.update({os.path.splitext(os.path.basename(v))[0].lower(): k.lower()
                 for k, v in (changes.get("editor_haks") or {}).items()})
    # matches any new hak name as a whole name, e.g. "acpv41_r1" in "acpv41_r1.hak is missing" but not inside a longer
    # name. Hak names may start or end with characters \b doesn't treat as word characters ("+sic11", "bvi80_v1.0"),
    # so the edges are spelled out: no name character (letters, digits, _ + - .) directly before or after.
    back_re = re.compile(r"(?<![\w+.\-])(" + "|".join(map(re.escape, sorted(back, key=len, reverse=True))) +
                         r")(?![\w+\-]|\.\w)", re.I) if back else None

    def sig(i):
        """Comparable signature of an issue: (category, node, detail without its 'used by ...' tail)."""
        # ignore the 'used by ...' tail: deleting one user of a missing resource is not a new problem
        # ... and where else the file was found (another module file beside the original, the toolset's working
        # folder): the clean build sits in another folder, so that tail differs or is absent there
        d = i["detail"] or ""
        if i["category"] in ELSEWHERE_CATS:          # only where that tail is written: no other text is ever cut
            d = nwn_sheets.without_elsewhere(d)
        d = re.sub(r"[;,]?\s*used by .*$", "", d)
        # ... and what was said about haks or the game not being loaded: the same finding whether the hak was missing
        # when the original was analysed and found for the build, or the other way round (its real severity is in
        # `was`) - a no-op build FAILed with four "new" findings after the hak was put in place (a second pass)
        d = re.sub(r"\s*\((?:\d+ hak\(s\)[^)]*|the base game) not loaded[^)]*\)", "", d)
        d = re.sub(r"\s*\(\d+ hak\(s\) the module lists were not loaded[^)]*\)", "", d)
        d = re.sub(r" - a note until the hak is found: .*$", "", d)
        d = re.sub(r" - \d+ hak\(s\) the module lists were not found \(.*$", "", d)
        if back_re:                     # a rebuilt hak has a new name - it is still the same hak
            d = back_re.sub(lambda m: back[m.group(1).lower()], d)
        if i["category"] == "include_cycle":
            # one cycle, whichever member it is reported on and where its text starts (1.5.10 and earlier reported it
            # on the member the walk happened to start from): judged by its members
            m_ = re.match(r"#include cycle: (.*?) \(", i["detail"] or "")
            return (i["category"], "*", " ".join(sorted(set(m_.group(1).split(" -> ")))) if m_ else d)
        if i["category"] == "missing_include":
            # "calls Fn()" is the finding; which definer the text names can change (one of several deleted, an
            # original analysed by an older version) - masked as in accepted issues (nwn_sheets.mask_libs)
            d = re.sub(r"'[^']*'(?: or '[^']*')*", "'*'", d) if d.startswith("calls ") else d
        if i["category"] in WORDING_ONLY:
            # whether it is there matters, not its wording: an original analysed by an earlier version has older text
            d = "*"
        elif i["category"] in COUNTED:
            d = "*"                      # judged by its count in is_new
        if i["category"] == "resource_conflict":
            # the clean module is re-indexed without the builder's override folder (players don't have it), so the
            # override is left out of both sides' list of places; a "conflict" left with one place is no conflict
            places = [p_ for p_ in d.split(": ", 1)[-1].split(" | ") if p_.strip() and p_.strip() != "override"]
            d = " | ".join(places) if len(places) > 1 else ""
        return (i["category"], i["node"], d)
    o_sig = {sig(i) for i in o_rep["issues"]}
    edited_scripts = {"script:" + os.path.basename(f).lower()[:-4] for f in changes.get("edited", []) + changes.get("added", [])
                      if f.lower().endswith(".nss")}
    # a conflict is only new if the clean module has a place the original didn't: lean haks drop identical copies,
    # so the same resource in FEWER places is the build working, not a new problem
    o_places = {}
    for i in o_rep["issues"]:
        if i["category"] == "resource_conflict":
            o_places.setdefault(i["node"], set()).update(p_ for p_ in sig(i)[2].split(" | ") if p_)

    def count_of(i):
        """The count a COUNTED issue's detail holds ("12 text field(s) in ...", "#include chain is 16 deep"), else 0.
        Searched, not matched at the start: include_depth's text begins with "#include"."""
        m_ = re.search(COUNTED.get(i["category"], "$^"), i.get("detail") or "")
        return int(m_.group(1).replace(",", "")) if m_ else 0
    # the original's count per (category, node): for locstring_both 0 when it was analysed with the check and had
    # none, None when analysed before the check existed (1.5.9's locstring_rules); portrait_files always existed
    o_counts = defaultdict(int)
    for i in o_rep["issues"]:
        if i["category"] in COUNTED:
            o_counts[(i["category"], i["node"])] += count_of(i)
    # the best (lowest) severity each signature had in the original: the same finding that was a note there and is a
    # warning or error now is new (an edit removing the script that gave a tag at run time; second adversarial pass)
    # a library's missing include names the scripts that lack it (`lacking`): the same finding is new when a script
    # joined that list (an edit that breaks a script that compiled - the text alone would not change; an adversarial probe)
    # (the list keeps at most nwn_analysis.LACKING_MAX names; lacking_count has them all, so a count that grew is new too)
    # library_lacking.json beside each report holds the whole lists (the report keeps the first 200): used when present
    def _full_lists(folder):
        try:
            d_ = json.load(open(os.path.join(folder, "library_lacking.json"), encoding="utf-8"))
            return d_ if isinstance(d_, dict) else {}
        except (OSError, ValueError):
            return {}
    o_full, c_full = _full_lists(orig_dir), _full_lists(clean_dir)

    def lacking_of(i, full):
        """The issue's whole `lacking` list when the side file has it, else the (capped) list in the report."""
        got = full.get(i.get("lacking_key") or "")
        return got if isinstance(got, list) else i["lacking"]
    o_lacking, o_lack_n = {}, defaultdict(int)
    for i in o_rep["issues"]:
        if i["category"] == "missing_include" and isinstance(i.get("lacking"), list):
            o_lacking.setdefault(sig(i), set()).update(lacking_of(i, o_full))
            o_lack_n[sig(i)] = max(o_lack_n[sig(i)], int(i.get("lacking_count") or len(i["lacking"])))
    rank = {"info": 0, "warning": 1, "error": 2}
    o_best = {}
    for i in o_rep["issues"]:
        k_ = sig(i)
        o_best[k_] = min(o_best.get(k_, 9), rank.get(i.get("was") or i["severity"], 1))

    def is_new(i):
        s_ = sig(i)
        if s_[2] == "":                          # a resource_conflict that only involved the override
            return False
        if i["category"] == "not_compiled" and i["node"] == "module":
            return False     # the grouping row (nwn_analysis.group_not_compiled): the per-script rows carry the finding
        if i["category"] in COUNTED:
            # fewer is the build (deletions, the localised-text fix) working: new only when the count grew. An
            # original analysed before 1.5.9 has no locstring_both count; the clean one is then not compared
            if i["category"] == "locstring_both" and not o_rep.get("locstring_rules"):
                return False
            return count_of(i) > o_counts[(i["category"], i["node"])]
        if i["category"] == "resource_conflict" and i["node"] in o_places:
            return not set(s_[2].split(" | ")) <= o_places[i["node"]]
        if s_ in o_best and o_best[s_] < rank.get(i.get("was") or i["severity"], 1):
            return True                  # the same finding, but worse than in the original
        if s_ in o_lacking and isinstance(i.get("lacking"), list) and (
                set(lacking_of(i, c_full)) - o_lacking[s_]
                or int(i.get("lacking_count") or len(i["lacking"])) > o_lack_n[s_]):
            return True                  # the same library finding, with a script that wasn't lacking before
        return s_ not in o_sig
    # "was": a severity the analysis lowered only because something wasn't loaded (nwn_analysis.include_notes - a hak the
    # module lists not found); the audit's analysis of the clean module has the same gap, so it judges the original one
    sev = lambda i: i.get("was") or i["severity"]  # noqa: E731
    # a script's identifier_load note is a warning grouped under one module warning (more than 25 near the limit):
    # its own count still decides, or an edit growing a shared include for 30 scripts would pass unseen (a second
    # adversarial pass)
    new_issues = [i for i in c_rep["issues"] if (sev(i) in ("error", "warning") or
                                                 (i["category"] in ("identifier_load", "include_depth")
                                                  and i["node"] != "module"))
                  and is_new(i)]
    # "not compiled" on a script you edited is reported by edits_compiled below (a WARN), not as a broken reference
    # (any severity: a new script nothing uses yet has its "not compiled" lowered to info, but still needs compiling)
    uncompiled_edits = [i for i in c_rep["issues"] if i["category"] == "not_compiled" and i["node"] in edited_scripts]
    new_issues = [i for i in new_issues if i not in uncompiled_edits]
    # an original analysed before 1.5.11 never judged a library's include order by the scripts that compile with it,
    # or reported prototypes that way: such findings may be in the original module too, so they are a warning to
    # analyse the original again, not proof the build broke something (a third adversarial pass: a no-op build FAILed)
    predates = [] if (o_rep.get("library_include_rules") or 0) >= 3 else [
        i for i in new_issues if i["category"] in ("missing_include", "include_cycle", "include_via_users",
                                                   "include_depth")]
    # (an original analysed before map_checks 2 is refused by the build - nwn_build - rather than excused here: excusing
    # its map findings let a broken transition pass as a warning, a second adversarial pass.) The clean module's own
    # map checks failing while the original's ran means its transitions went unchecked: that fails the check
    map_unchecked = bool(o_rep.get("map_checks")) and not c_rep.get("map_checks")
    new_issues = [i for i in new_issues if i not in predates]
    new_errors = [i for i in new_issues if sev(i) == "error"]
    # an edited script whose .ncs was carried over from the original: the game runs the OLD compiled code
    compiled_now = {c.lower() for c in changes.get("compiled", [])}
    stale_ncs = sorted(sn[7:] for sn in edited_scripts
                       if sn[7:] not in compiled_now and os.path.isfile(os.path.join(clean_folder, sn[7:] + ".ncs")))
    if uncompiled_edits or stale_ncs:
        check("edits_compiled", "Edited/new scripts were compiled", "WARN",
              [f"{i['node'][7:]}.nss has no compiled .ncs - it will not run until compiled (install nwn_script_comp "
               "or compile in the toolset)" for i in uncompiled_edits] +
              [f"{x}.nss was edited but {x}.ncs is still the ORIGINAL compiled version - the game runs the old code until "
               "you compile it (toolset: Build > Compile, or install nwn_script_comp)" for x in stale_ncs],
              "Scripts changed in the editor need compiling.")
    elif edited_scripts:
        check("edits_compiled", "Edited/new scripts were compiled", "PASS",
              [f"{len(edited_scripts)} edited/new script(s) have compiled .ncs files"], "")
    # include_users - proves every script that #includes an edited include got a new .ncs in this build
    # (include_users lists only scripts with a .nss source; the build warns about the others)
    if changes.get("edited_includes"):
        users = changes.get("include_users") or []
        stale = sorted(set(users) - compiled_now)
        check("include_users", "Every script that includes an edited include was recompiled",
              "FAIL" if stale else "PASS",
              ([f"{x}.ncs is still the ORIGINAL compiled version although it includes an edited include "
                f"({', '.join(changes['edited_includes'])}) - the game would run the old code" for x in stale] or
               [f"{len(users)} script(s) recompiled because they include {', '.join(changes['edited_includes'])}"]),
              "An include is copied into every script that uses it when that script is compiled, so editing an include "
              "changes nothing in game until all of them are recompiled.")
    check("references", "No new broken references or validation errors",
          "FAIL" if new_errors or map_unchecked else ("WARN" if new_issues or predates else "PASS"),
          ([f"NEW {i.get('was') or i['severity']}: {i.get('label') or i['node']}: {i['detail']}" for i in new_issues] or
           [f"clean module issues: {_counts_sentence(c_rep['summary']['issues'])} (original: "
            f"{_counts_sentence(o_rep['summary']['issues'])})"]) +
          [f"not compared - the original was analysed by an older version (Overview -> Analyse again, then build "
           f"again): {i['severity']}: {i.get('label') or i['node']}: {i['detail']}" for i in predates] +
          ([f"the clean module's area checks failed, so its area transitions were not checked: "
            f"{(c_rep.get('map_summary') or {}).get('error') or 'no map checks in its report'}"] if map_unchecked else []),
          "Full validation re-run on the clean module and compared with the original.")

    # 6 areas / placed objects - proves every kept area keeps its listing in module.ifo and its object counts per type.
    # Counted from the copies players get: an override folder's copy of an area (the user's own or a server's, read
    # by the original's analysis only) is left out, as _player_objects does - the clean module never has it
    def area_counts(rep, db_):
        counts = defaultdict(lambda: defaultdict(int))
        for _nid, area, cls in db_.execute("SELECT o.node, o.area, o.class FROM objects o JOIN files f ON f.id=o.file_id "
                                           "JOIN sources s ON s.id=f.source_id WHERE o.is_blueprint=0 AND s.kind != 'override'"):
            counts[f"area:{(area or '').lower()}"][cls] += 1
        return {a["node"]: (a["in_module_list"], dict(counts.get(a["node"], {}))) for a in rep["areas"]}
    oa, ca = area_counts(o_rep, odb), area_counts(c_rep, cdb)
    ev = []
    for a, v in oa.items():
        if a in removed_nodes:
            continue
        if a not in ca:
            ev.append(f"area missing: {a}")
        elif ca[a] != v:
            ev.append(f"{a}: objects/listing changed {v} -> {ca[a]}")
    check("areas", "Every kept area has the same placed objects", "FAIL" if ev else "PASS",
          ev or [f"{len([a for a in oa if a not in removed_nodes])} area(s) identical in object counts"],
          "Per-area counts of creatures, doors, placeables, items, stores, triggers, waypoints, encounters.")

    # 6b placements: every kept placed object is exactly where it was (position, and its whole record apart from logged rewrites)
    def placements(db_):
        """Placed objects of the copies players get (an override folder's copy of an area is left out: the original's
        analysis read it, the clean module's never does - a third adversarial test, 2026-10-30)."""
        return {r[0]: (r[1], r[2], r[3], r[4], r[5]) for r in db_.execute(
            "SELECT o.node, o.area, o.template, o.tag, o.x, o.y FROM objects o JOIN files f ON f.id=o.file_id "
            "JOIN sources s ON s.id=f.source_id WHERE o.is_blueprint=0 AND s.kind != 'override'")}
    op, cp = placements(odb), placements(cdb)
    olabels = o_rep.get("labels") or {}
    lbl = lambda nid: olabels.get(nid, nid)  # noqa: E731
    # areas whose .git (placed objects) you changed in the editor: differences there are deliberate, so WARN not FAIL
    edited_areas = {f.lower()[:-4] for f in changes.get("edited", []) if f.lower().endswith(".git")}
    # tag changes the build logged on placed objects (bulk blueprint changes): (area, object path) -> new tag
    logged_tags = {(os.path.splitext(os.path.basename(c["file"]))[0].lower(), c["field"][:-4]): c["new"]
                   for c in changes.get("field_changes", []) if c["file"].lower().endswith(".git") and
                   str(c.get("field", "")).endswith("/Tag")}
    moved, gone, by_edit = [], [], []
    for nid, (area, tpl, tag, x, y) in op.items():
        if f"area:{area}" in removed_nodes:
            continue
        if nid not in cp:
            (by_edit if (area or "").lower() in edited_areas else gone).append(nid); continue
        carea, ctpl, ctag, cx, cy = cp[nid]
        if ctag != tag and logged_tags.get(((area or "").lower(), nid.split(":", 2)[2])) == ctag:
            tag = ctag                        # a logged bulk tag change (it followed its blueprint)
        if (cx, cy) != (x, y) or ctag != tag or carea != area:
            what = f"{lbl(nid)}: ({x}, {y}) -> ({cx}, {cy})" + (f", tag {tag} -> {ctag}" if ctag != tag else "")
            (by_edit if (area or "").lower() in edited_areas else moved).append(what)
    check("placements", "Every placed object keeps its position, tag and area",
          "FAIL" if (moved or gone) else ("WARN" if by_edit else "PASS"),
          [f"moved: {m}" for m in moved[:10]] + [f"missing: {lbl(g_)}" for g_ in gone[:10]] +
          [f"changed by your edits (deliberate - check it): {m}" for m in by_edit[:10]] or
          [f"{len(op)} placed objects verified (only blueprint links were re-pointed where logged)"],
          "Positions and identity of all placed creatures, doors, placeables, items, stores, triggers, waypoints, encounters compared.")

    # 7 quests - proves the journal (module.jrl) keeps every category and the same entry IDs in the same order
    oq = {q["tag"]: [e["id"] for e in q["entries"]] for q in o_rep["quests"] if q.get("in_journal", True)}
    cq = {q["tag"]: [e["id"] for e in q["entries"]] for q in c_rep["quests"] if q.get("in_journal", True)}
    ev = [f"quest changed/missing: {t}" for t in oq if cq.get(t) != oq[t]]
    check("quests", "Journal quests and entries preserved", "FAIL" if ev else "PASS",
          ev or [f"{len(oq)} quest(s) identical"], "module.jrl categories and entry IDs compared.")

    # 8 conversations - proves every kept conversation has the same entry, reply and start counts (structure, not text)
    oc = {c["name"]: (c["entries"], c["replies"], c["starts"]) for c in o_rep["conversations"]}
    cc = {c["name"]: (c["entries"], c["replies"], c["starts"]) for c in c_rep["conversations"]}
    ev = [f"conversation changed/missing: {nm}" for nm in oc if f"dlg:{nm}" not in removed_nodes and cc.get(nm) != oc[nm]]
    check("conversations", "Conversations preserved node-for-node", "FAIL" if ev else "PASS",
          ev or [f"{len(cc)} conversation(s) identical in structure"], "Entry/reply/start counts compared.")

    # 9 everything that was in use is still present and in use - reachability over each dependency graph
    og = nwn_analysis.Graph(odb)
    cg = nwn_analysis.Graph(cdb)

    # what a loaded campaign database names is in use on both sides (the database is the server's, the same for the
    # original and the clean module; without it a minimal lean hak could drop such items with a PASS)
    db_words = nwn_analysis.database_words(orig_dir)
    g_db_named = og.db_named(db_words) if db_words else set()

    def roots_of(g, avoid=()):
        """The module and its own files (palettes excluded: they list every blueprint, which is not a real use) and
        what the loaded database names, without the nodes in `avoid`."""
        return ({"module"} | {k for k, v in g.nodes.items() if v["in_module"] and k not in avoid and
                              (v["type"] == "2da" or (k.startswith("file:") and not k.endswith(".itp")))}
                | (g.db_named(db_words) if db_words else set()))

    def live(g):
        """Module nodes reachable from roots_of(g)."""
        return {k for k in g.reachable(roots_of(g)) if g.nodes.get(k, {}).get("in_module")}
    # The original's analysis read the override folders (the builder's own, and copies of a server's); the clean
    # module is re-indexed without them (players don't have them). A resource that only an override provided is "in
    # use" in the original and absent from the clean index, but the build did not remove it - players never had it:
    # a note, not lost. So is what was in use only THROUGH such a resource (an item a loot table in a server's
    # override lists): the original's reach is worked out as the clean module's re-index sees it (_reach_as_clean):
    # not through override-only resources, and never along a reference only an override's copy made.
    override_only = _override_only_nodes(odb, og)
    # the game's own includes were read for the original but can't be for the clean module (the game folder is not
    # there now - a build on another machine): the chains through them are left out of the original's reach too,
    # rather than every module script reached only that way counting as lost (an adversarial pass)
    def _base_read(d_):
        try:
            return int(dict(d_.execute("SELECT key, value FROM meta").fetchall()).get("base_index") or 0) > 0
        except (sqlite3.Error, ValueError):
            return False
    no_game = _base_read(odb) and not _base_read(cdb)
    o_live = {k for k in _reach_as_clean(og, roots_of(og, override_only), override_only, no_game)
              if og.nodes.get(k, {}).get("in_module")}
    c_live = live(cg)
    # Only those still in the clean module are kept and become a note; one that is no longer in it at all (and that
    # the plan didn't remove) is still a loss.
    only_through = [k for k in live(og) - o_live - set(override_only)
                    if not k.startswith(("tag:", "var:")) and k not in c_live and k not in removed_nodes]
    through_override = sorted(k for k in only_through if cg.nodes.get(k, {}).get("in_module"))
    gone_too = {k for k in only_through if not cg.nodes.get(k, {}).get("in_module")}
    # tag: and var: nodes are names used at run time (object tags, local variables), not files: not counted here
    lost_all = sorted(k for k in (o_live | gone_too) - c_live if k not in removed_nodes and not k.startswith(("tag:", "var:")))
    lost = [k for k in lost_all if k not in override_only]
    # a removed node the loaded database names is a loss whatever the plan said (the plan came from a report that
    # may not have seen the database; nwn_build refuses that, this is the second lock)
    lost += [f"{k} (named in the loaded campaign database)" for k in sorted(removed_nodes & g_db_named)]
    from_override = [k for k in lost_all if k in override_only]
    note = ([f"not counted: {len(from_override)} resource(s) the original found only in an override folder "
             f"(players don't get them, with or without this build), e.g. "
             + ", ".join(og.label(k) for k in from_override[:5])] if from_override else [])
    note += ([f"not counted: {len(through_override)} resource(s) in use only through override files (for example "
              f"items a loot table there lists; still in the clean module, the build kept them), e.g. "
              + ", ".join(og.label(k) for k in through_override[:5])] if through_override else [])
    capped = nwn_analysis.database_capped(orig_dir)
    if capped:
        note.append("the loaded campaign database was too big to scan completely: items it names past the cap are "
                    "not known to this check (minimal lean haks were not used for that reason)")
    check("in_use", "Everything that was in use is still present and reachable",
          "FAIL" if lost else ("WARN" if capped else "PASS"),
          ([f"no longer present/reachable: {og.label(k)}" for k in lost] or [f"{len(c_live)} in-use resources verified"])
          + note,
          "Reachability from module.ifo recomputed on both modules" + (" (against the lean haks)" if changes.get("lean_haks") else "") + ".")
    if changes.get("lean_haks"):
        # every 2da row the original used must still be identical with the lean haks in place (in practice: every
        # cell of the copy of each 2da the game loads, compared by (table, row, column))
        o2, c2 = _player_2da_cells(odb), _player_2da_cells(cdb)
        unchanged = sorted(k for k, v in changes["lean_haks"].items() if v.get("unchanged"))
        diff = [k for k in o2 if o2[k] != c2.get(k)]
        check("lean_haks", "Lean haks keep every 2da table identical", "FAIL" if diff else "PASS",
              [f"{k[0]}.2da row {k[1]} {k[2]} changed" for k in diff[:10]] or
              [f"{sum(1 for v in changes['lean_haks'].values() if not v.get('unchanged'))} rebuilt lean hak(s): " +
               (", ".join(f"{k} → {v.get('new_name', k)} {v['bytes_in'] / 1e6:.1f}→{v['bytes_out'] / 1e6:.1f} MB"
                          for k, v in changes["lean_haks"].items() if not v.get("unchanged")) or "none")] +
              ([f"{len(unchanged)} hak(s) left as they are (nothing to drop), checked from their own folder: " +
                ", ".join(unchanged[:20])] if unchanged else []),
              "2da tables compared cell by cell between original haks and lean haks.")

    # 9b nothing kept still points at something removed (catches refs the rewriter could not re-point).
    # Walks the ORIGINAL graph's incoming references of each removed node and reports one only if the clean graph
    # still has the same reference (same source, same kind) and its source is a kept, in-module, in-use resource
    merged_nodes = {d["node"] for d in changes["deleted"] if d["status"] == "merged"}
    rewritten_files = set(changes["rewritten"])
    kept = set(og.nodes) - removed_nodes
    dangling = []
    for nid in removed_nodes:
        for s_, k, v in og.rev.get(nid, []):
            if s_ in removed_nodes or s_ not in kept or s_.startswith(("tag:", "var:")) or k == "tag_provider":
                continue
            if not og.nodes.get(s_, {}).get("in_module"):
                continue
            if nid in merged_nodes and k in nwn_analysis.REWRITABLE_KINDS | {"spawns", "name_ref"}:
                continue  # re-pointed by the builder (verified by the 'modified' and 'references' checks)
            if s_ not in o_live and nid not in merged_nodes:
                continue  # only unused files still point at it
            if not any(src == s_ and kind == k for src, kind, _v in cg.rev.get(nid, [])):
                continue  # the clean module no longer has this reference (re-pointed in your edits)
            dangling.append(f"{og.label(s_)} still refers to removed {og.label(nid)} ({k}{': ' + v if v else ''})")
    check("dangling", "Nothing in use still points at a removed resource", "FAIL" if dangling else "PASS",
          dangling or ["no remaining references to removed resources"],
          "Every reference in the original dependency graph to a removed file was checked.")

    # 10 official compiler - proves every script of the clean module compiles. The original is compiled too (only
    # when the clean compile ran), so failures it already had are WARN and only new ones FAIL. compile_module copies
    # the scripts to a temp folder and runs the compiler there, without a shell, so neither module is written
    comp = nwn_compile.compile_module(clean_folder, compiler, nwn_root, dirs, nwn_user=nwn_user)
    if comp["status"] != "ran":
        check("compile", "All scripts compile with the official compiler",
              "SKIPPED" if comp["status"] == "skipped" else "WARN",
              [("compiler could not run: " if comp["status"] != "skipped" else "") + (comp.get("reason") or "")[:400]],
              "Install nwn_script_comp (neverwinter.nim) and set the NWN install folder on the Modules page.")
    else:
        orig = nwn_compile.compile_module(odb.execute("SELECT value FROM meta WHERE key='module_path'").fetchone()[0],
                                          compiler, nwn_root, dirs, nwn_user=nwn_user)
        o_fail = {k for k, v in orig.get("results", {}).items() if v}
        c_fail = {k: v for k, v in comp["results"].items() if v}
        new_fail = {k: v for k, v in c_fail.items() if k not in o_fail}
        check("compile", "All scripts compile with the official compiler",
              "FAIL" if new_fail else ("WARN" if c_fail else "PASS"),
              [f"NEW failure {k}: {v[0]}" for k, v in new_fail.items()] +
              [f"pre-existing failure {k}: {v[0]}" for k, v in c_fail.items() if k in o_fail] or
              [f"{comp['ok']} script(s) compiled"], f"Compiler: {comp.get('compiler')}")

    statuses = [c["status"] for c in checks]
    # a skipped compile means scripts are unverified: never a clean PASS
    verdict = "FAIL" if "FAIL" in statuses else \
        ("PASS WITH WARNINGS" if ("WARN" in statuses or "SKIPPED" in statuses) else "PASS")
    result = dict(verdict=verdict, checks=checks, when=time.strftime("%Y-%m-%d %H:%M:%S"),
                  original=o_rep["summary"]["module_path"], clean=clean_folder, mod=mod,
                  summary=changes["summary"], git=(changes.get("git") or {}).get("hint"))
    with open(os.path.join(build_dir, "audit.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1, ensure_ascii=False)
    write_audit_md(os.path.join(build_dir, "audit.md"), result)
    if verbose:
        print(f"  AUDIT: {verdict}  " + "  ".join(f"{c['id']}={c['status']}" for c in checks) +
              f"  ({time.time() - t0:.1f}s)", flush=True)
    odb.close(); cdb.close()
    return result




def write_audit_md(path, r):
    """Write audit.md (verdict, then one table row per check with up to 6 evidence lines) from the audit result r."""
    icon = {"PASS": "✅", "FAIL": "❌", "WARN": "⚠️", "SKIPPED": "⏭️"}
    L = [f"# Audit: {r['verdict']}", "", f"- Original: `{r['original']}`", f"- Clean: `{r['clean']}`",
         f"- .mod: `{r['mod']}`", f"- Run: {r['when']}", ""]
    L += ["| Check | Result | Evidence |", "|---|---|---|"]
    for c in r["checks"]:
        L.append(f"| {c['title']} | {icon.get(c['status'], '')} {c['status']} | {'<br>'.join(c['evidence'][:6])} |")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")




def main(argv=None):
    """Command line: re-run the deterministic audit of an existing build.

    python nwn_audit.py <original analysis folder> <build folder> <clean module name> [--compiler X] [--nwn-root X]
    Returns the exit code: 0 the audit ran (its verdict is in audit.md / audit.json), 2 an input is missing - the
    original analysis (no index.sqlite), the build's changes.json or the clean module folder - with one line saying
    which. Checked first because sqlite3 would otherwise create an empty index.sqlite in a mistyped folder."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("original", help="the ORIGINAL module's analysis folder (nwn_workspace/<module>)")
    ap.add_argument("build", help="the build folder (holds changes.json, <name>/ and <name>.mod)")
    ap.add_argument("name", help="the clean module's name (e.g. <module>_clean)")
    ap.add_argument("--compiler")
    ap.add_argument("--nwn-root")
    ap.add_argument("--nwn-user")
    a = ap.parse_args(argv)     # no include depth option: the audit always uses the original analysis's
    if not os.path.isfile(os.path.join(a.original, "index.sqlite")):
        print(f"No analysis found in {a.original} (it has no index.sqlite) - give the original module's analysis "
              "folder, e.g. nwn_workspace/<module>")
        return 2
    if not os.path.isfile(os.path.join(a.build, "changes.json")):
        print(f"No build found in {a.build} (it has no changes.json) - give the folder Build & audit wrote, e.g. "
              "nwn_workspace/<module>/build")
        return 2
    if not os.path.isdir(os.path.join(a.build, a.name)):
        print(f"Not found: {os.path.join(a.build, a.name)} - check the clean module's name")
        return 2
    try:
        audit(a.original, a.build, a.name, a.compiler, a.nwn_root, a.nwn_user)
    except ValueError as ex:
        print(ex)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
