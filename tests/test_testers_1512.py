"""Testers' reports on 1.5.11 (Vault thread, 2026-11-09/10), each a check so it can't come back.

- Dyes "share the same properties and only icon/tag changes": the game's own dyes (x2_it_dyeC00...) cast the same
  spell, and the spell reads the colour from the tag - items that cast a spell group as look-alikes only with the
  same tag.
- "Creatures with an appearance of a combat dummy should not report missing AI scripts": rows of appearance.2da
  whose LABEL names a dummy, or whose NAME is cmbtdummy (the game's combat_dummy and object* rows), are skipped.
- A library whose definer is reached only through base-game includes (x3_inc_horse -> ... -> the module's own copy
  of x0_i0_partywide -> the definer) was an error naming 64 scripts that compile: the base game's includes are now
  read from its data; without the game's data, an unread include the library pastes above its call is a note.

Run: python tests/test_testers_1512.py   (ends "N/M checks passed")
"""
import _harness as h  # noqa: F401 - first: isolates the workspace and the compiler before toolkit modules load
import os
import sys

import nwnlib as n  # noqa: E402
from _gff import root, loc, w, R, X, LST, WORD, stand_in_ncs, item_fields  # noqa: E402

check = h.check


def ifo(**extra):
    """A module.ifo with the given extra fields."""
    return n.write_gff(root("IFO ", Mod_Name=loc("T"), Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []), **extra))


def base_include_chain(tmp):
    """inc_instances includes x3_inc_horse (base game), which includes x3_inc_skin (base), which includes
    x0_i0_partywide - the module's own copy, which includes _sh_inc_arkh, the definer of GetNumPCsInArea."""
    game = os.path.join(tmp, "game")
    n.write_key_bif(game, {("x3_inc_horse", "nss"): b'#include "x3_inc_skin"\nint HorseOk() { return 1; }\n',
                           ("x3_inc_skin", "nss"): b'#include "x0_i0_partywide"\nint SkinOk() { return 1; }\n',
                           ("x0_i0_partywide", "nss"): b"int GetNumberPartyMembers(object o) { return 1; }\n"})
    mod = os.path.join(tmp, "chain")
    os.makedirs(mod)
    w(mod, "module.ifo", ifo(Mod_OnModLoad=(R, "craftroom_enter")))
    w(mod, "_sh_inc_arkh.nss", "int GetNumPCsInArea(object oArea) { return 0; }\n")
    w(mod, "x0_i0_partywide.nss", '#include "_sh_inc_arkh"\nint GetNumberPartyMembers(object o) { return 1; }\n')
    w(mod, "inc_instances.nss", '#include "inc_arrays"\n#include "x3_inc_horse"\n'
                                "int InstanceEmpty(object a) { return GetNumPCsInArea(a) == 0; }\n")
    w(mod, "inc_arrays.nss", "int ArrayOk() { return 1; }\n")
    w(mod, "craftroom_enter.nss", '#include "inc_instances"\nvoid main() { InstanceEmpty(OBJECT_SELF); }\n')
    w(mod, "craftroom_enter.ncs", stand_in_ncs("craftroom_enter"))
    mi = lambda rep: [i for i in rep["issues"] if i["category"] in ("missing_include", "include_via_users")  # noqa
                      and i["node"] == "script:inc_instances" and i["detail"].startswith(("calls ", "uses "))]
    rep = h.analyse(mod, os.path.join(tmp, "chain_an"), nwn_root=game)
    check("a definer reached through base-game includes (and the module's copy of one): no finding",
          not mi(rep), mi(rep))
    inc_notes = [i for i in rep["issues"] if i["category"] == "missing_include" and "x3_inc_horse" in i["detail"]]
    check("... and including the game's own x3_inc_horse is no 'not found in module' note when the game is read",
          not inc_notes, inc_notes)
    orph = [i for i in rep["issues"] if i["category"] == "orphan_library" and i["node"] == "script:x0_i0_partywide"]
    check("... and the module's copy of x0_i0_partywide, included by the game's x3_inc_skin, is no orphan library",
          not orph, orph)
    notes = [i["node"] for i in rep["issues"] if i["category"] == "base_game_script"]
    check("... and a game include that only another game include uses gets no 'uses base-game script' note",
          "script:x3_inc_skin" not in notes and "script:x3_inc_horse" in notes, notes)
    # a build on a machine without the game folder (analysed on the PC, built on a server): the chains read from the
    # game for the original are left out of its reach, so a no-op build loses nothing
    import contextlib
    import io
    import nwn_build
    os.rename(game, game + "_gone")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            log = nwn_build.build(os.path.join(tmp, "chain_an"), dict(delete=[], merge=[]), name="chain_clean",
                                  verbose=False, audit_kwargs=dict(compiler=h.NO_COMPILER))
    finally:
        os.rename(game + "_gone", game)
    iu = {c["id"]: c for c in log["audit"]["checks"]}["in_use"]
    check("a no-op build where the game folder can't be read any more: nothing counts as lost", iu["status"] != "FAIL", iu)
    rep2 = h.analyse(mod, os.path.join(tmp, "chain_an2"))
    check("... without the game's data: a note (the library pastes an unread include above its call), not an error",
          [i["severity"] for i in mi(rep2)] == ["info"], mi(rep2))


def dyes(tmp):
    """Two dyes (Cast Spell, the same subtype, different tag and name) are no look-alike group; two swords with the
    same properties and different names still are."""
    mod = os.path.join(tmp, "dyes")
    os.makedirs(mod)
    w(mod, "module.ifo", ifo())
    for rr, tag, nm, base, props in (("dye_red", "it_dye_c02", "Red dye", 24, (15,)),
                                     ("dye_blue", "it_dye_c20", "Blue dye", 24, (15,)),
                                     ("sword_a", "SWORD_A", "Old sword", 1, (6,)),
                                     ("sword_b", "SWORD_B", "Rusty sword", 1, (6,))):
        w(mod, f"{rr}.uti", n.write_gff(root("UTI ", **item_fields(rr, tag, nm, base=base, props=props))))
    rep = h.analyse(mod, os.path.join(tmp, "dyes_an"))
    groups = [sorted(m["node"] for m in d["members"]) for d in rep["duplicates"]
              if d["category"] == "Item - same stats, different name/look"]
    check("dyes that differ only by tag are no 'same stats' group; look-alike swords still are",
          groups == [["bp:sword_a.uti", "bp:sword_b.uti"]], groups)


def dummies(tmp):
    """A combat dummy (the game's row 201, or a module appearance.2da row labelled as a dummy) whose OnDamaged script
    never calls the AI: no creature_ai warning; a goblin with the same script: warned."""
    mod = os.path.join(tmp, "dummy")
    os.makedirs(mod)
    w(mod, "module.ifo", ifo())
    w(mod, "dmg_note.nss", 'void main() { SpeakString("ouch"); }\n')
    w(mod, "dmg_note.ncs", stand_in_ncs("dmg_note"))
    w(mod, "appearance.2da", "2DA V2.0\n\n LABEL NAME RACE\n0 Dwarf ARR_Dwarf d\n1 Goblin ARR_Gob c_goblin\n"
                             "2 Training_Dummy cmbtx c_mydummy\n3 objectStool cmbtdummy PLC_X99\n")
    for rr, app in (("cr_dummy", 2), ("cr_stool", 3), ("cr_goblin", 1)):
        w(mod, f"{rr}.utc", n.write_gff(root("UTC ", TemplateResRef=(R, rr), Tag=(X, rr.upper()),
                                             FirstName=loc(rr), Appearance_Type=(WORD, app),
                                             ScriptDamaged=(R, "dmg_note"), ScriptAttacked=(R, "dmg_note"))))
    rep = h.analyse(mod, os.path.join(tmp, "dummy_an"))
    ai = sorted({i["node"] for i in rep["issues"] if i["category"] == "creature_ai"})
    check("combat dummies and object creatures (by their appearance.2da row) get no AI warning; a goblin does",
          ai == ["bp:cr_goblin.utc"], ai)
    # no appearance.2da in the module and no game data: the game's own combat_dummy row (201) is still known
    mod2 = os.path.join(tmp, "dummy2")
    os.makedirs(mod2)
    w(mod2, "module.ifo", ifo())
    w(mod2, "dmg_note.nss", 'void main() { SpeakString("ouch"); }\n')
    w(mod2, "dmg_note.ncs", stand_in_ncs("dmg_note"))
    for rr, app in (("cr_dummy", 201), ("cr_goblin", 1)):
        w(mod2, f"{rr}.utc", n.write_gff(root("UTC ", TemplateResRef=(R, rr), Tag=(X, rr.upper()),
                                              FirstName=loc(rr), Appearance_Type=(WORD, app),
                                              ScriptDamaged=(R, "dmg_note"))))
    rep2 = h.analyse(mod2, os.path.join(tmp, "dummy2_an"))
    ai2 = sorted({i["node"] for i in rep2["issues"] if i["category"] == "creature_ai"})
    check("... without the game's table: its combat_dummy row (201) is still skipped", ai2 == ["bp:cr_goblin.utc"], ai2)


def base_definer(tmp):
    """The game's own include defines the function too (the official compiler: compiles) - no error once the game's
    includes are read (an adversarial pass found a false error here)."""
    game = os.path.join(tmp, "game2")
    n.write_key_bif(game, {("x0_base", "nss"): b"int Foo() { return 1; }\n"})
    mod = os.path.join(tmp, "bdef")
    os.makedirs(mod)
    w(mod, "module.ifo", ifo(Mod_OnModLoad=(R, "m")))
    w(mod, "mycopy.nss", "int Foo() { return 2; }\n")
    w(mod, "lib.nss", "int UseFoo() { return Foo(); }\n")
    w(mod, "m.nss", '#include "x0_base"\n#include "lib"\nvoid main() { UseFoo(); }\n')
    w(mod, "m.ncs", stand_in_ncs("m"))
    rep = h.analyse(mod, os.path.join(tmp, "bdef_an"), nwn_root=game)
    bad = [i for i in rep["issues"] if i["category"] == "missing_include" and i["severity"] == "error"]
    check("a game include that defines the function counts as its definer: no error", not bad, bad)


def override_of_game_include(tmp):
    """An override folder's x3_inc_horse includes the definer, the game's doesn't: the players' copy (the game's) is
    judged, in the original as in the build audit's clean re-analysis - so a no-op build passes."""
    import contextlib
    import io
    import nwn_build
    game = os.path.join(tmp, "game3")
    n.write_key_bif(game, {("x3_inc_horse", "nss"): b"int HorseOk() { return 1; }\n"})
    mod = os.path.join(tmp, "ovb")
    od = os.path.join(tmp, "ovb_o", "override")
    os.makedirs(mod)
    os.makedirs(od)
    w(mod, "module.ifo", ifo(Mod_OnModLoad=(R, "u1")))
    w(mod, "def_foo.nss", "int Foo() { return 1; }\n")
    w(mod, "lib.nss", '#include "x3_inc_horse"\nint UseFoo() { return Foo(); }\n')
    w(mod, "u1.nss", '#include "lib"\nvoid main() { UseFoo(); }\n')
    w(mod, "u1.ncs", stand_in_ncs("u1"))
    w(od, "x3_inc_horse.nss", '#include "def_foo"\nint HorseOk() { return 1; }\n')
    out = os.path.join(tmp, "ovb_an")
    rep = h.analyse(mod, out, nwn_root=game, extra_overrides=[od])
    got = [i["severity"] for i in rep["issues"] if i["category"] == "missing_include" and i["node"] == "script:lib"
           and i["detail"].startswith("calls ")]
    check("an override copy of a game include: the game's copy (the players') is judged", got == ["error"], got)
    with contextlib.redirect_stdout(io.StringIO()):
        log = nwn_build.build(out, dict(delete=[], merge=[]), name="ovb_clean", verbose=False,
                              audit_kwargs=dict(compiler=h.NO_COMPILER))
    ref = {c["id"]: c for c in log["audit"]["checks"]}["references"]
    check("... and a build that changes nothing passes the audit", ref["status"] == "PASS", ref)


def include_loops(tmp):
    """An #include loop compiles when every file in it has code before the #include that continues the loop (the
    official compiler skips a file it has already started); with only comments or other #includes there it fails
    (INCLUDE RECURSIVE). The PRC has ten loops of the first kind and compiles; each verdict here is the compiler's."""
    cases = {"loop_ok": ('int A();\n#include "b"\nint A() { return 1; }\n',
                         'int B();\n#include "a"\nint B() { return 2; }\n', "info"),
             "loop_bad": ('// a\n#include "b"\nint A() { return 1; }\n',
                          'int B();\n#include "a"\nint B() { return 2; }\n', "error"),
             # a re-enters the loop through c before its code (a -> c -> a fails) while the loop the walk reports,
             # a -> b -> c -> a, has code before each of its #includes: judged per file over the group (an
             # adversarial probe; the compiler: c.nss(2): INCLUDE RECURSIVE)
             "loop_side": ('#include "c"\nint A();\n#include "b"\nint A() { return 1; }\n',
                           'int B();\n#include "c"\nint B() { return 2; }\n', "error")}
    for tag, (a, b, want) in cases.items():
        mod = os.path.join(tmp, tag)
        os.makedirs(mod)
        w(mod, "module.ifo", ifo(Mod_OnModLoad=(R, "m")))
        w(mod, "a.nss", a)
        w(mod, "b.nss", b)
        if tag == "loop_side":
            w(mod, "c.nss", 'int C();\n#include "a"\nint C() { return 3; }\n')
        w(mod, "m.nss", '#include "a"\nvoid main() { A(); B(); }\n')
        w(mod, "m.ncs", stand_in_ncs("m"))
        got = [i["severity"] for i in h.analyse(mod, os.path.join(tmp, tag + "_an"))["issues"]
               if i["category"] == "include_cycle"]
        check(f"include loop ({tag}): {want}, as the compiler says", got == [want], got)


def identifier_counts(tmp):
    """The PRC's 3,340 scripts were each a warning at 84% of the identifier limit (they compile): the warning starts
    at 90%, and more than IDENTIFIER_GROUP scripts near it are one module warning listing them."""
    import types
    import nwn_lints as L
    big = "\n".join(f"const int N{k} = {k};" for k in range(int(L.IDENTIFIER_LIMIT * 0.93)))
    mid = "\n".join(f"const int M{k} = {k};" for k in range(int(L.IDENTIFIER_LIMIT * 0.85)))
    users = [f"u{k}" for k in range(L.IDENTIFIER_GROUP + 5)]
    g = types.SimpleNamespace(fwd={**{f"script:{u}": [("script:big", "include", "line 1")] for u in users},
                                   "script:v": [("script:mid", "include", "line 1")]})
    src = {"big": big, "mid": mid, **{u: "void main() { }" for u in users}, "v": "void main() { }"}
    out = L.identifier_load(g, src, users + ["v"])
    warn = [i for i in out if i["severity"] == "warning"]
    check("identifier load: 85% is nothing; many scripts at 93% are one module warning listing them, each a note",
          len(warn) == 1 and warn[0]["node"] == "module" and len(warn[0]["places"]) == len(users)
          and not [i for i in out if i["node"] == "script:v"]
          and sum(1 for i in out if i["severity"] == "info") == len(users), [(i["severity"], i["node"]) for i in out][:5])


def persona_notes(tmp):
    """Running the toolkit on the game's own modules (2026-11-10), and the independent review of the fixes:
    - a tag lookup of a game ITEM blueprint's resref is a note (players carry the game's items in); a game creature
      nothing places or creates can't be found by its tag: still a warning;
    - a conversation a script starts through a variable is found when the game has it; without the game's file list a
      game-looking name is a note, never silently dropped;
    - a creature whose four combat events are all empty is a note (faction holder, cutscene actor); some empty: warning;
    - the game's own haks in <install>/data/hk are found, and the hak editor never writes there."""
    game = os.path.join(tmp, "pgame")
    n.write_key_bif(game, {("nw_it_picks003", "uti"): b"x", ("nw_chicken", "utc"): b"x",
                           ("x2_associate", "dlg"): b"x"})
    mod = os.path.join(tmp, "pmod")
    os.makedirs(mod)
    w(mod, "module.ifo", ifo(Mod_OnModLoad=(R, "p_load"), Mod_HakList=(LST, [st_hak("gamehak")])))
    w(mod, "p_load.nss", 'void main()\n{\n    object a = GetObjectByTag("NW_IT_PICKS003");\n'
                         '    object b = GetObjectByTag("NW_CHICKEN");\n    string s = "x2_associate";\n'
                         '    BeginConversation(s);\n    string t = "nw_gone_conv";\n    BeginConversation(t);\n'
                         '    CreateObject(OBJECT_TYPE_CREATURE, "cr_holder", GetStartingLocation());\n'
                         '    CreateObject(OBJECT_TYPE_CREATURE, "cr_half", GetStartingLocation());\n}\n')
    w(mod, "p_load.ncs", stand_in_ncs("p_load"))
    four = dict(ScriptAttacked=(R, ""), ScriptDamaged=(R, ""), ScriptOnNotice=(R, ""), ScriptEndRound=(R, ""))
    w(mod, "cr_holder.utc", n.write_gff(root("UTC ", TemplateResRef=(R, "cr_holder"), Tag=(X, "CR_HOLDER"),
                                             FirstName=loc("Faction holder"), Appearance_Type=(WORD, 1), **four)))
    some = dict(four, ScriptAttacked=(R, "nw_c2_default5"), ScriptDamaged=(R, "nw_c2_default6"))
    w(mod, "cr_half.utc", n.write_gff(root("UTC ", TemplateResRef=(R, "cr_half"), Tag=(X, "CR_HALF"),
                                           FirstName=loc("Half"), Appearance_Type=(WORD, 1), **some)))
    hk = os.path.join(game, "data", "hk")
    os.makedirs(hk)
    h.pack_hak(os.path.join(tmp, "empty_hakdir") if os.path.isdir(os.path.join(tmp, "empty_hakdir"))
               else _mkdir(os.path.join(tmp, "empty_hakdir")), os.path.join(hk, "gamehak.hak"))
    rep = h.analyse(mod, os.path.join(tmp, "pmod_an"), nwn_root=game)
    tags = {i["node"]: i["severity"] for i in rep["issues"] if i["category"] == "unknown_tag"}
    check("a tag lookup of a game item's resref is a note; of a game creature nothing places, still a warning",
          tags.get("tag:NW_IT_PICKS003") == "info" and tags.get("tag:NW_CHICKEN") == "warning", tags)
    convs = [i["detail"] for i in rep["issues"] if i["category"] == "missing_conversation"]
    check("a game conversation started through a variable is found; a missing one is still reported",
          not [d for d in convs if "x2_associate" in d] and [d for d in convs if "nw_gone_conv" in d], convs)
    rep0 = h.analyse(mod, os.path.join(tmp, "pmod_an0"))
    conv0 = {i["detail"].split("'")[1]: i["severity"] for i in rep0["issues"] if i["category"] == "missing_conversation"}
    check("... without the game's file list, game-looking names started through a variable are notes, not dropped",
          conv0.get("x2_associate") == "info" and conv0.get("nw_gone_conv") == "info", conv0)
    ai = {i["node"]: i["severity"] for i in rep["issues"] if i["category"] == "creature_ai"
          and i["detail"].startswith("empty combat")}
    check("all four combat events empty: a note; some empty: a warning",
          ai.get("bp:cr_holder.utc") == "info" and ai.get("bp:cr_half.utc") == "warning", ai)
    import json
    import sqlite3
    db = sqlite3.connect(os.path.join(tmp, "pmod_an", "index.sqlite"))
    try:
        meta = dict(db.execute("SELECT key, value FROM meta"))
        hak_paths = [p_ for (p_,) in db.execute("SELECT path FROM sources WHERE kind='hak'")]
    finally:
        db.close()
    check("a hak in the game's data/hk folder is found (the premium modules' haks)",
          not json.loads(meta.get("haks_missing") or "[]") and any(p_.endswith("gamehak.hak") for p_ in hak_paths),
          (meta.get("haks_missing"), hak_paths))
    import nwn_hakedit as HE
    user_hak = os.path.join(tmp, "user_hak", "x.hak")
    check("the hak editor knows the game's data folder (never writes there) from a hak of the user's",
          HE.in_game_install(os.path.join(hk, "gamehak.hak")) and not HE.in_game_install(user_hak))
    src = open(HE.__file__, encoding="utf-8").read()
    check("... and Add to hak folder and Restore both refuse such a hak",
          src.count("if in_game_install(proj[\"source\"]):") == 2)


def _mkdir(d):
    """Make folder d (and parents); returns d."""
    os.makedirs(d, exist_ok=True)
    return d


def st_hak(name):
    """A Mod_HakList entry naming hak `name`."""
    from _gff import st
    return st(8, Mod_Hak=(X, name))


def identifier_group_signature(tmp):
    """The grouped identifier_load warning's text must not change when one script of the group is deleted (its text
    is its signature for by-design ticks and the build audit), and the audit judges each script's own count."""
    import types
    import nwn_lints as L
    import nwn_audit as A
    import re
    big = "\n".join(f"const int N{k} = {k};" for k in range(int(L.IDENTIFIER_LIMIT * 0.93)))

    def group(k):
        users = [f"u{j}" for j in range(k)]
        g = types.SimpleNamespace(fwd={f"script:{u}": [("script:big", "include", "line 1")] for u in users})
        out = L.identifier_load(g, {"big": big, **{u: "void main() { }" for u in users}}, users)
        return [i for i in out if i["node"] == "module"]
    a, b = group(L.IDENTIFIER_GROUP + 5), group(L.IDENTIFIER_GROUP + 4)
    check("the grouped warning reads the same with one script fewer", a and b and a[0]["detail"] == b[0]["detail"],
          (a[0]["detail"] if a else None, b[0]["detail"] if b else None))
    m_ = re.match(A.COUNTED["identifier_load"], "about 15,100 names come in through its includes (limit 16,000)")
    check("the audit reads a script's own count with its thousands comma", m_ and m_.group(1) == "15,100", m_)


def second_pass(tmp):
    """The second adversarial pass on the 1.5.12 fixes, each a reproducible probe (include layouts: the official
    compiler's verdict): the lexer reads #include as the compiler does and counts only real code; a build refuses an
    analysis whose area checks are older or failed; the audit fails a clean module whose area checks failed; one odd
    tileset section no longer stops every map check; the hak editor's game-folder check sees links and any capitals."""
    import json
    # every one of these loops fails to compile (INCLUDE RECURSIVE); the toolkit called them "compiles" or missed them
    bad = {"bom": (b'\xef\xbb\xbf// header\n#include "b"\nint A() { return 1; }\n',
                   b'\xef\xbb\xbf// header\n#include "a"\nint B() { return 1; }\n'),
           "dollar": ('$\n#include "b"\nint A() { return 1; }\n', '@\n#include "a"\nint B() { return 1; }\n'),
           "nospace": ('#include"b"\nint A() { return 1; }\n', '#include"a"\nint B() { return 1; }\n'),
           "twoonline": ('#include "x" #include "b"\nint a_p();\n#include "b"\nint A() { return 1; }\n',
                         'int b_p();\n#include "a"\nint B() { return 1; }\n'),
           "nextline": ('#include\n"b"\nint a_p();\n#include "b"\nint A() { return 1; }\n',
                        'int b_p();\n#include "a"\nint B() { return 1; }\n')}
    got = {}
    for tag, (a, b) in bad.items():
        mod = os.path.join(tmp, "lx_" + tag)
        os.makedirs(mod)
        w(mod, "module.ifo", ifo(Mod_OnModLoad=(R, "m")))
        w(mod, "a.nss", a)
        w(mod, "b.nss", b)
        w(mod, "x.nss", "// nothing\n")
        w(mod, "m.nss", '#include "a"\nvoid main() { }\n')
        w(mod, "m.ncs", stand_in_ncs("m"))
        got[tag] = [i["severity"] for i in h.analyse(mod, os.path.join(tmp, f"lx_{tag}_an"))["issues"]
                    if i["category"] == "include_cycle"]
    check("include loops the compiler rejects (byte-order mark, stray $, #include\"b\", two on a line, name on the "
          "next line): errors", all(v == ["error"] for v in got.values()), got)

    # a build of an analysis whose area checks are older, or failed, is refused (excusing them let a broken
    # transition pass as a warning)
    import nwn_build
    import contextlib
    import io
    mod = os.path.join(tmp, "mc")
    os.makedirs(mod)
    w(mod, "module.ifo", ifo())
    out = os.path.join(tmp, "mc_an")
    h.analyse(mod, out)
    rp = os.path.join(out, "report.json")
    good = json.load(open(rp, encoding="utf-8"))
    whys = []
    for change in ({"map_checks": 1}, {"map_checks": None, "map_summary": {"error": "map checks failed: boom"}}):
        r_ = dict(good, **change)
        if r_.get("map_checks") is None:
            r_.pop("map_checks")
        json.dump(r_, open(rp, "w", encoding="utf-8"))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                nwn_build.build(out, dict(delete=[], merge=[]), name="mc_clean", verbose=False,
                                audit_kwargs=dict(compiler=h.NO_COMPILER))
            whys.append("")
        except ValueError as e:
            whys.append(str(e))
    json.dump(good, open(rp, "w", encoding="utf-8"))
    check("build: an analysis with older area checks is refused (Analyse again); one whose area checks failed names why",
          "Press Analyse again" in whys[0] and "area checks failed (map checks failed: boom)" in whys[1], whys)
    # the clean module's area checks failing while the original's ran: the audit's references check FAILs
    import nwn_minimap
    real = nwn_minimap.map_checks
    nwn_minimap.map_checks = lambda *a, **k: ([], dict(error="map checks failed: forced"))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            log = nwn_build.build(out, dict(delete=[], merge=[]), name="mc_clean2", verbose=False,
                                  audit_kwargs=dict(compiler=h.NO_COMPILER))
    finally:
        nwn_minimap.map_checks = real
    ref = {c["id"]: c for c in log["audit"]["checks"]}["references"]
    check("audit: the clean module's area checks failing (transitions unchecked) fails the references check",
          ref["status"] == "FAIL" and any("area checks failed" in str(e) for e in ref["evidence"]), ref)

    check("a tileset section like [TILE²] is skipped, not a crash that stops every map check",
          nwn_minimap.parse_set("[TILES]\nCount=1\n[TILE²]\nModel=x\n[TILE0]\nModel=y\n") == {0: {"model": "y"}},
          nwn_minimap.parse_set("[TILE0]\nModel=y\n"))

    import nwn_hakedit as HE
    game = os.path.join(tmp, "g2")
    os.makedirs(os.path.join(game, "data", "hk"))
    os.makedirs(os.path.join(game, "lang"))
    open(os.path.join(game, "data", "Nwn_Base.KEY"), "wb").close()
    elsewhere = os.path.join(tmp, "elsewhere.hak")
    open(elsewhere, "wb").close()
    link = os.path.join(game, "data", "hk", "linked.hak")
    try:
        os.symlink(elsewhere, link)
        linked = HE.in_game_install(link)
    except (OSError, NotImplementedError):
        linked = True                       # no symbolic links here (Windows without the right): nothing to test
    check("hak editor: a game hak found through a link, and a key file with other capitals, are the game's",
          linked and HE.in_game_install(os.path.join(game, "data", "hk", "x.hak"))
          and not HE.in_game_install(elsewhere))


def main():
    """Run every case; returns the exit code (tests/_harness.summary)."""
    with h.tempdir() as tmp:
        base_include_chain(tmp)
        dyes(tmp)
        dummies(tmp)
        base_definer(tmp)
        override_of_game_include(tmp)
        include_loops(tmp)
        identifier_counts(tmp)
        persona_notes(tmp)
        identifier_group_signature(tmp)
        second_pass(tmp)
    return h.summary()


if __name__ == "__main__":
    sys.exit(main())
