"""Tester reports after 1.5.12 (2026-11-17, the NWVault thread), each a check:

- "I use nwn_script_comp with the include depth limit set to 32": the toolkit's own compiles (Validate, edits,
  builds) ran at the compiler's default of 16, so a package with deeper #include chains (the PRC) failed with
  INCLUDE TOO MANY LEVELS. Settings > Compiler include depth is passed as --max-include-depth, and the error says
  where to set it.
- portrait_files: "only lists a handful of rows. Clicking on it doesn't show any of them" - every row is in the
  issue's places (the Issues page's "All N places") and in reports/portraits_missing.csv.

Run: python tests/test_testers_1513.py   (ends "N/M checks passed")
"""
import _harness as h  # noqa: F401 - first: isolates the workspace and the compiler before toolkit modules load
import csv
import os
import sys

sys.path.insert(0, h.ROOT)
import nwnlib as n  # noqa: E402
from _harness import check  # noqa: E402
from _gff import root, loc, w, R, LST  # noqa: E402

# a stand-in compiler that behaves like nwn_script_comp at its include depth limit: a script whose name starts with
# "deep" fails with INCLUDE TOO MANY LEVELS unless --max-include-depth is 32 or more
DEPTH_COMPILER = r'''
import os, sys
a = sys.argv[1:]
depth = int(a[a.index("--max-include-depth") + 1]) if "--max-include-depth" in a else 16
files = [x for x in a if x.lower().endswith(".nss")]                # compile_files: the scripts
if not files and os.path.isdir(a[-1]):                               # compile_module: the folder
    files = [os.path.join(a[-1], f) for f in sorted(os.listdir(a[-1]))]
out = a[a.index("-d") + 1] if "-d" in a else None
bad = False
for p in files:
    f = os.path.basename(p)
    if f.lower().endswith(".nss") and f.lower().startswith("deep") and depth < 32:
        print("E [00:00:00] " + p + ": deep_inc.nss(1): ERROR: INCLUDE TOO MANY LEVELS")
        bad = True
    elif out and f.lower().endswith(".nss"):
        open(os.path.join(out, f[:-4].lower() + ".ncs"), "wb").write(b"NCS V1.0")
sys.exit(1 if bad else 0)
'''


def include_depth(tmp):
    """The include depth setting reaches the compiler, and the error says where to set it."""
    import nwn_compile
    import nwn_dashboard as D
    comp = h.fake_compiler(os.path.join(tmp, "dc"), DEPTH_COMPILER)
    mod = os.path.join(tmp, "dmod")
    os.makedirs(mod)
    w(mod, "deep_script.nss", 'void main() { }\n')
    os.environ.pop(nwn_compile.DEPTH_ENV, None)
    r16 = nwn_compile.compile_module(mod, comp)
    err = (r16.get("results") or {}).get("deep_script") or [""]
    import nwn_sheets
    iss = [i for i in nwn_sheets.all_issues({"issues": []}, r16) if i["category"] == "compile_error"]
    check("compiler at its default depth: the compiler's text is the detail, unchanged (ticks still match), and How "
          "to fix names Settings > Compiler include depth",
          r16["status"] == "ran" and err[0] == "deep_inc.nss(1): ERROR: INCLUDE TOO MANY LEVELS" and iss
          and iss[0]["detail"] == err[0] and "Settings > Compiler include depth" in iss[0].get("fix", ""), iss)
    html = open(os.path.join(h.ROOT, "dashboard.html"), encoding="utf-8").read()
    check("... the page gives the same fix (nwn_compile.DEPTH_FIX)", "const DEPTH_FIX = " + __import__("json").dumps(
        nwn_compile.DEPTH_FIX) + ";" in html)
    D.apply_compiler_settings(dict(compiler_include_depth="32"))
    try:
        r32 = nwn_compile.compile_module(mod, comp)
        check("Settings > Compiler include depth 32 is passed to the compiler (the script compiles)",
              r32["status"] == "ran" and r32["failed"] == 0, r32)
        check("... as --max-include-depth 32", nwn_compile.depth_args() == ["--max-include-depth", "32"])
    finally:
        D.apply_compiler_settings(dict(compiler_include_depth=""))
    got = []
    for v in ("", "16", "abc", "²", "３２", "0", "201", " 32 "):
        D.apply_compiler_settings(dict(compiler_include_depth=v))
        got.append((v, nwn_compile.depth_args()))
    D.apply_compiler_settings(dict(compiler_include_depth=""))
    check("blank, 16, text, a superscript or full-width digit, 0 or over 200: the compiler's default (no argument); "
          "' 32 ' is 32", [g for _v, g in got] == [[], [], [], [], [], [], [], ["--max-include-depth", "32"]], got)
    check("a saved '²' never stops the dashboard: settings are typed to a blank depth",
          D._typed_settings({"compiler_include_depth": "²"})["compiler_include_depth"] == ""
          and D._typed_settings({"compiler_include_depth": 32})["compiler_include_depth"] == "32")
    saved = D.api_settings(dict(compiler_include_depth="999"))
    check("saving a depth outside 1-200 warns and the default is used",
          any("include depth" in x for x in saved["warnings"]) and nwn_compile.depth_args() == [], saved["warnings"])
    D.api_settings(dict(compiler_include_depth=""))
    import contextlib
    import io
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code32 = nwn_compile.main([mod, "--compiler", comp, "--max-include-depth", "32"])
            code_bad = nwn_compile.main([mod, "--compiler", comp, "--max-include-depth", "999"])
    finally:
        os.environ.pop(nwn_compile.DEPTH_ENV, None)
    check("nwn_compile.py --max-include-depth 32 compiles the deep script; 999 is refused with a sentence",
          code32 == 0 and code_bad == 2 and "give a number from 1 to 200" in buf.getvalue(), (code32, code_bad,
                                                                                            buf.getvalue()[-200:]))
    # the build's compile path (compile_files) gets the same argument
    out_dir = os.path.join(tmp, "dout")
    os.makedirs(out_dir)
    os.environ[nwn_compile.DEPTH_ENV] = "32"
    try:
        rf = nwn_compile.compile_files(mod, ["deep_script"], out_dir, comp)
    finally:
        os.environ.pop(nwn_compile.DEPTH_ENV, None)
    check("the build's compiles (compile_files) use the depth too", rf["status"] == "ran"
          and not any(rf["results"].values()), rf)


def portrait_rows(tmp):
    """Every missing portrait row is listed: in the issue's places and in reports/portraits_missing.csv."""
    mod = os.path.join(tmp, "pmod")
    os.makedirs(mod)
    rows = "".join(f"{k}  miss{k:02d}_\n" for k in range(12))
    w(mod, "portraits.2da", "2DA V2.0\n\n   BaseResRef\n" + rows)
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("Portraits"), Mod_Entry_Area=(R, "a1"),
                                          Mod_Area_list=(LST, []))))
    out = os.path.join(tmp, "pmod_an")
    rep = h.analyse(mod, out)
    pf = [i for i in rep["issues"] if i["category"] == "portrait_files"]
    places = pf[0].get("places") if pf else []
    check("portraits: every missing row is in the issue's places, not six of them",
          len(places) == 12 and places[0].startswith("row 0: miss00_") and places[-1].startswith("row 11: miss11_"),
          places)
    check("portraits: the detail text is unchanged (by-design ticks still match)",
          pf and pf[0]["detail"].startswith("12 portrait row(s) have no po_<name><size> texture"), pf)
    p = os.path.join(out, "reports", "portraits_missing.csv")
    got = list(csv.DictReader(open(p, encoding="utf-8-sig"))) if os.path.isfile(p) else []
    check("portraits: reports/portraits_missing.csv has every row and the picture names looked for",
          len(got) == 12 and got[3]["base_resref"] == "miss03_" and "po_miss03_m" in got[3]["pictures"], got[:2])
    check("portraits: report.json doesn't carry the full list (it is in the CSV)", "portrait_rows" not in rep)
    check("portraits: How to fix points at the list and at places the toolkit can't read",
          "portraits_missing.csv" in pf[0].get("fix", "") and "custom BIF" in pf[0].get("fix", ""), pf[0].get("fix"))


def depth_lint_and_build(tmp):
    """The include_depth check judges at the compiler's real limit (16, or the setting): a chain of 16 #include files
    is an error (the compiler stops there - checked with it), 12 a warning; at 32 neither. A build refuses when the
    setting changed since the analysis (its audit would compare chains judged at different limits)."""
    import types
    import nwn_lints
    import nwn_compile

    def chain(nm, k):
        fwd = {f"script:{nm}": [(f"script:{nm}_0", "include", "line 1")]}
        for j in range(k - 1):
            fwd[f"script:{nm}_{j}"] = [(f"script:{nm}_{j + 1}", "include", "line 1")]
        return fwd
    g = types.SimpleNamespace(fwd={**chain("d16", 16), **chain("d15", 15), **chain("d14", 14), **chain("d13", 13)})
    os.environ.pop(nwn_compile.DEPTH_ENV, None)
    sev = {i["label"]: i["severity"] for i in nwn_lints.include_depth(g, ["d16", "d15", "d14", "d13"])}
    check("include depth at the default 16: 16 deep is an error, 14 and 15 warnings, 13 nothing",
          sev == {"d16": "error", "d15": "warning", "d14": "warning"}, sev)
    os.environ[nwn_compile.DEPTH_ENV] = "32"
    try:
        sev32 = {i["label"]: i["severity"] for i in nwn_lints.include_depth(g, ["d16", "d15", "d14", "d13"])}
    finally:
        os.environ.pop(nwn_compile.DEPTH_ENV, None)
    check("... at Settings > Compiler include depth 32: 16 deep is fine", sev32 == {}, sev32)
    many = {}
    for k in range(30):
        many.update(chain(f"w{k:02d}", 14 + k % 2))
    many.update(chain("deep", 16))
    gm = types.SimpleNamespace(fwd=many)
    res = nwn_lints.include_depth(gm, [f"w{k:02d}" for k in range(30)] + ["deep"], limit=16)
    mod_w = [i for i in res if i["node"] == "module"]
    check("more than 25 scripts close to the limit: one module warning listing them (deepest first), each a note; "
          "the one at the limit stays an error",
          len(mod_w) == 1 and mod_w[0]["severity"] == "warning" and len(mod_w[0]["places"]) == 30
          and mod_w[0]["places"][0].endswith("15 deep") and not any(c.isdigit() for c in mod_w[0]["detail"].split(
              "limit of")[0].replace("25", ""))
          and sum(1 for i in res if i["severity"] == "info") == 30
          and [i["label"] for i in res if i["severity"] == "error"] == ["deep"], [(i["label"], i["severity"]) for i
                                                                                 in res][:5])

    import contextlib
    import io
    import nwn_build
    mod = os.path.join(tmp, "bmod")
    os.makedirs(mod)
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("B"), Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    out = os.path.join(tmp, "bmod_an")
    rep = h.analyse(mod, out)
    check("the analysis records the include depth it judged by", rep.get("include_depth_limit") == 16, rep.get(
        "include_depth_limit"))
    os.environ[nwn_compile.DEPTH_ENV] = "32"
    why = ""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            nwn_build.build(out, dict(delete=[], merge=[]), name="b_clean", verbose=False,
                            audit_kwargs=dict(compiler=h.NO_COMPILER))
    except ValueError as e:
        why = str(e)
    finally:
        os.environ.pop(nwn_compile.DEPTH_ENV, None)
    check("a build at another include depth than the analysis is refused (Analyse again)",
          "include depth is 32 now" in why and "made with 16" in why, why)


def pinned_audit(tmp):
    """The audit judges at the ORIGINAL's include depth whatever the environment says (a second adversarial pass: an
    audit at 200 passed a chain that fails at the original's 16), a build pins its depth against Settings saved
    mid-build, and an original from before these rules is refused, not audited."""
    import contextlib
    import io
    import json
    import threading
    import nwn_audit
    import nwn_build
    import nwn_compile
    with nwn_compile.pinned_depth(16):
        os.environ[nwn_compile.DEPTH_ENV] = "200"
        seen = []
        t = threading.Thread(target=lambda: seen.append(nwn_compile.include_depth()))
        t.start(); t.join()
        here = nwn_compile.include_depth()
    os.environ.pop(nwn_compile.DEPTH_ENV, None)
    check("a pinned depth wins on its own thread; another thread still sees Settings", here == 16 and seen == [200],
          (here, seen))
    mod = os.path.join(tmp, "amod")
    os.makedirs(mod)
    for k in range(15):                       # m -> c0 -> ... -> c14: 15 files open at once, one under the limit
        w(mod, f"c{k}.nss", (f'#include "c{k + 1}"\n' if k < 14 else "") + f"int F{k}() {{ return {k}; }}\n")
    w(mod, "m.nss", '#include "c0"\nvoid main() { }\n')
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("A"), Mod_OnModLoad=(R, "m"), Mod_Entry_Area=(R, "a1"),
                                          Mod_Area_list=(LST, []))))
    out = os.path.join(tmp, "amod_an")
    rep = h.analyse(mod, out)
    sev = [i["severity"] for i in rep["issues"] if i["category"] == "include_depth"]
    check("15 nested includes: a warning, not an error", sev == ["warning"], sev)
    os.makedirs(os.path.join(out, "edits"), exist_ok=True)
    w(os.path.join(out, "edits"), "c14.nss", '#include "c15"\nint F14() { return 14; }\n')
    w(os.path.join(out, "edits"), "c15.nss", 'int F15() { return 15; }\n')
    comp = h.fake_compiler(os.path.join(tmp, "afc"))  # compiles anything: the include_depth check alone must FAIL it
    with contextlib.redirect_stdout(io.StringIO()):
        log = nwn_build.build(out, dict(delete=[], merge=[]), name="a_clean", verbose=False,
                              audit_kwargs=dict(compiler=comp))
    ref = {c["id"]: c for c in log["audit"]["checks"]}["references"]
    check("an edit making the chain 16 deep FAILs the audit (NEW include_depth error)",
          ref["status"] == "FAIL" and any("16 deep" in e for e in ref["evidence"]), ref["evidence"][:2])
    check("the build records the depth it compiled at", log.get("include_depth") == 16, log.get("include_depth"))
    os.environ[nwn_compile.DEPTH_ENV] = "200"
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            again = nwn_audit.audit(out, os.path.join(out, "build"), "a_clean", compiler=comp, verbose=False)
    finally:
        os.environ.pop(nwn_compile.DEPTH_ENV, None)
    ref2 = {c["id"]: c for c in again["checks"]}["references"]
    check("re-auditing with the environment at 200 still judges at the original's 16 (still FAIL)",
          ref2["status"] == "FAIL", ref2["evidence"][:2])
    rp = os.path.join(out, "report.json")
    good = json.load(open(rp, encoding="utf-8"))
    old = dict(good, library_include_rules=3)
    old.pop("include_depth_limit", None)
    json.dump(old, open(rp, "w", encoding="utf-8"))
    try:
        why = ""
        try:
            nwn_audit.audit(out, os.path.join(out, "build"), "a_clean", compiler=h.NO_COMPILER, verbose=False)
        except ValueError as e:
            why = str(e)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = nwn_audit.main([out, os.path.join(out, "build"), "a_clean", "--compiler", h.NO_COMPILER])
    finally:
        json.dump(good, open(rp, "w", encoding="utf-8"))
    check("an original from before these rules is refused, not audited (and nwn_audit.py says so, exit 2)",
          "analyse the original again" in why and code == 2 and "analyse the original again" in buf.getvalue(),
          (why, code))


def copies_and_old_builds(tmp):
    """Depth is walked through the copy the compiler uses (a second adversarial pass: the merged lines of a shadowed
    copy hid a real 16-deep chain); a build that recorded no depth counts as 16; odd JSON is refused, not crashed."""
    import json
    import nwn_audit
    import nwn_compile
    hd = os.path.join(tmp, "copyhak")
    mod = os.path.join(tmp, "copymod")
    os.makedirs(hd)
    os.makedirs(mod)
    for k in range(15):
        w(mod, f"c{k}.nss", (f'#include "c{k + 1}"\n' if k < 14 else "") + f"int F{k}() {{ return {k}; }}\n")
    w(mod, "c15.nss", "int F15() { return 15; }\n")
    # the hak's lib (the copy that wins) starts the chain at c0: 16 files open - the compiler stops
    w(hd, "lib.nss", '#include "c0"\n#include "c8"\nint L() { return 0; }\n')
    w(hd, "c14.nss", '#include "c15"\nint F14() { return 14; }\n')
    # the module's shadowed lib names c8 first: walked merged, c0 -> ... looked 8 deep
    w(mod, "lib.nss", '#include "c8"\n#include "c0"\nint L() { return 0; }\n')
    w(mod, "m.nss", '#include "lib"\nvoid main() { }\n')
    hak = os.path.join(tmp, "copyhak.hak")
    h.pack_hak(hd, hak)
    from _gff import st, X
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("C"), Mod_OnModLoad=(R, "m"), Mod_Entry_Area=(R, "a1"),
                                          Mod_Area_list=(LST, []), Mod_HakList=(LST, [st(8, Mod_Hak=(X, "copyhak"))]))))
    rep = h.analyse(mod, os.path.join(tmp, "copymod_an"), haks=[hak])
    sev = {i["label"]: i["severity"] for i in rep["issues"] if i["category"] == "include_depth"}
    check("include depth is walked through the copy the compiler uses (the hak's lib: 16 deep, an error)",
          sev.get("m") == "error", sev)

    out = os.path.join(tmp, "amod_an")                 # pinned_audit's analysis and build
    rp, cp = os.path.join(out, "report.json"), os.path.join(out, "build", "changes.json")
    good_r, good_c = open(rp, encoding="utf-8").read(), open(cp, encoding="utf-8").read()
    whys = {}
    try:
        for tag, rtext, ctext in (("bad report", "[]", good_c), ("cut report", good_r[:40], good_c),
                                  ("no depth, original 32", good_r.replace('"include_depth_limit": 16',
                                                                           '"include_depth_limit": 32'),
                                   json.dumps({k: v for k, v in json.loads(good_c).items() if k != "include_depth"}))):
            open(rp, "w", encoding="utf-8").write(rtext)
            open(cp, "w", encoding="utf-8").write(ctext)
            try:
                nwn_audit.audit(out, os.path.join(out, "build"), "a_clean", compiler=h.NO_COMPILER, verbose=False)
                whys[tag] = "audited"
            except ValueError as e:
                whys[tag] = str(e)
    finally:
        open(rp, "w", encoding="utf-8").write(good_r)
        open(cp, "w", encoding="utf-8").write(good_c)
    check("a damaged report.json is refused with a sentence, not a crash",
          "can't be read" in whys["bad report"] and "can't be read" in whys["cut report"], whys)
    check("a build that recorded no include depth counts as 16: against an original at 32 it is refused",
          "include depth 16, but the original was analysed at 32" in whys["no depth, original 32"], whys)
    bad = ""
    try:
        with nwn_compile.pinned_depth("abc"):
            pass
    except ValueError as e:
        bad = str(e)
    check("pinning an invalid depth raises (never a silent 16)", "not a number from 1 to 200" in bad, bad)


def hardening(tmp):
    """Running the toolkit as the testers do (no game folder; a hak not found; the game's own modules; a folder of
    sources) - each finding from that run, as a check:
    - while a listed hak isn't loaded, "missing" findings it may provide are notes (one error: hak_not_loaded), and
      area_without_are no longer tells the builder to delete the "leftover" files of areas whose .are is in the hak;
    - with no game folder set, the Issues page says so (a warning), not only the Overview;
    - CreateObject written over several lines keeps its object type; an untyped name uses the game's blueprint type;
    - a chain close to the include limit through the game's own includes alone is a note;
    - a folder of sources with nothing compiled gets one warning, not one per script;
    - findings that name a few examples list every one under All places."""
    import types
    import nwn_lints
    from _gff import st, X, WORD
    mod = os.path.join(tmp, "hmod")
    os.makedirs(mod)
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("H"), Mod_OnModLoad=(R, "h_load"),
                                          Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []),
                                          Mod_HakList=(LST, [st(8, Mod_Hak=(X, "gonehak"))]))))
    w(mod, "h_load.nss", 'void main()\n{\n    object o = GetObjectByTag("IN_THE_HAK");\n'
                         '    CreateObject(OBJECT_TYPE_CREATURE, "h_npc", GetStartingLocation());\n'
                         '    CreateObject(OBJECT_TYPE_PLACEABLE,\n                 "h_portal",\n'
                         '                 GetStartingLocation());\n    ExecuteScript("h_inhak", o);\n}\n')
    w(mod, "h_load.ncs", b"NCS V1.0B" + b"\x00" * 8)
    w(mod, "h_npc.utc", n.write_gff(root("UTC ", TemplateResRef=(R, "h_npc"), Tag=(X, "H_NPC"), FirstName=loc("N"),
                                         Conversation=(R, "conv_in_hak"), Appearance_Type=(WORD, 1))))
    w(mod, "hakarea.git", n.write_gff(root("GIT ")))
    rep = h.analyse(mod, os.path.join(tmp, "hmod_an"))
    by = {}
    for i in rep["issues"]:
        by.setdefault(i["category"], []).append(i)
    soft = {c: sorted({i["severity"] for i in by.get(c, [])}) for c in
            ("missing_conversation", "area_without_are", "unknown_tag", "missing_script", "missing_blueprint")}
    check("a listed hak not loaded: missing conversation / script / blueprint, unknown tag and area-without-.are are "
          "notes that say so", all(v == ["info"] for v in soft.values())
          and all("not loaded" in i["detail"] and "gonehak" in i["detail"] for c in soft for i in by[c]), soft)
    check("... and the one error is the hak itself", [i["severity"] for i in by.get("hak_not_loaded", [])] == ["error"])
    awa = by["area_without_are"][0]
    check("... area_without_are's fix starts with loading the hak, not with deleting the files",
          awa["fix"].startswith("First load the missing haks"), awa["fix"][:120])
    check("no game folder set: the Issues page says the base game was not read (a warning)",
          [i["severity"] for i in by.get("base_game_not_found", [])] == ["warning"], by.get("base_game_not_found"))
    portal = [i["node"] for i in by["missing_blueprint"]]
    check("CreateObject(OBJECT_TYPE_PLACEABLE, <next line> \"h_portal\") is a placeable blueprint (.utp)",
          "bp:h_portal.utp" in portal and "bp:h_portal.utc" not in portal, portal)

    game = os.path.join(tmp, "hgame")
    n.write_key_bif(game, {("plc_gameportal", "utp"): b"x"})
    mod2 = os.path.join(tmp, "hmod2")
    os.makedirs(mod2)
    w(mod2, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("H2"), Mod_OnModLoad=(R, "g_load"),
                                           Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    w(mod2, "g_load.nss", 'void main()\n{\n    string s = "plc_gameportal";\n'
                          '    CreateObject(nType, "plc_gameportal", GetStartingLocation());\n}\n')
    w(mod2, "g_load.ncs", b"NCS V1.0B" + b"\x00" * 8)
    rep2 = h.analyse(mod2, os.path.join(tmp, "hmod2_an"), nwn_root=game)
    w(mod2, "g_item.nss", 'void main() { CreateItemOnObject("plc_gameportal", OBJECT_SELF); }\n')
    w(mod2, "g_item.ncs", b"NCS V1.0B" + b"\x00" * 8)
    w(mod2, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("H2"), Mod_OnModLoad=(R, "g_load"),
                                           Mod_OnHeartbeat=(R, "g_item"), Mod_Entry_Area=(R, "a1"),
                                           Mod_Area_list=(LST, []))))
    rep2b = h.analyse(mod2, os.path.join(tmp, "hmod2b_an"), nwn_root=game)
    it = [(i["node"], i["severity"]) for i in rep2b["issues"] if i["category"] == "missing_blueprint"
          and i["severity"] != "info"]
    check("CreateItemOnObject of a name the game has only as a placeable is still a missing item blueprint",
          it == [("bp:plc_gameportal.uti", "error")], it)
    mb = [(i["node"], i["severity"]) for i in rep2["issues"] if i["category"] == "missing_blueprint"]
    check("an untyped CreateObject of a name the game has as a placeable is not a missing creature blueprint",
          not [x for x in mb if x[1] != "info"] and not [i for i in rep2["issues"]
                                                         if i["category"] == "base_game_not_found"], mb)

    def chain(nm, files):
        fwd = {f"script:{nm}": [(f"script:{files[0]}", "include", "line 1")]}
        for a, b in zip(files, files[1:]):
            fwd[f"script:{a}"] = [(f"script:{b}", "include", "line 1")]
        return fwd
    gfiles = [f"x2_inc_{k}" for k in range(14)]
    g = types.SimpleNamespace(fwd={**chain("spell", gfiles), **chain("mine", ["my_lib"] + gfiles[:13])})
    res = {i["label"]: i["severity"] for i in nwn_lints.include_depth(g, ["spell", "mine"], limit=16,
                                                                      game_includes=gfiles)}
    check("14 deep through the game's own includes alone: a note; with one of the module's own in the chain: a warning",
          res == {"spell": "info", "mine": "warning"}, res)
    tie = {"script:t": [("script:" + gfiles[0], "include", "line 1"), ("script:own0", "include", "line 2")]}
    tie.update({k: v for k, v in chain("spell", gfiles).items() if k != "script:spell"})
    own = [f"own{k}" for k in range(14)]
    tie.update({k: v for k, v in chain("x", own).items() if k != "script:x"})
    rt = [i["severity"] for i in nwn_lints.include_depth(types.SimpleNamespace(fwd=tie), ["t"], limit=16,
                                                         game_includes=gfiles)]
    check("two equally deep chains, the game's first and the module's own second: a warning (not order-dependent)",
          rt == ["warning"], rt)

    src = os.path.join(tmp, "srcmod")
    os.makedirs(src)
    w(src, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("S"), Mod_OnModLoad=(R, "s00"),
                                          Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    for k in range(30):                       # each runs the next, so all are in use
        w(src, f"s{k:02d}.nss", 'void main() { ExecuteScript("s%02d", OBJECT_SELF); }\n' % ((k + 1) % 30))
    rep3 = h.analyse(src, os.path.join(tmp, "srcmod_an"))
    nc = [i for i in rep3["issues"] if i["category"] == "not_compiled"]
    check("a folder of sources (30 scripts, none compiled): one warning for the module listing them; each script a "
          "note that keeps its real severity for the build audit (was)",
          [(i["node"], len(i["places"])) for i in nc if i["severity"] == "warning"] == [("module", 30)]
          and sum(1 for i in nc if i["severity"] == "info" and i.get("was") == "warning") == 30,
          [(i["node"], i["severity"]) for i in nc][:3])
    check("hak-missing notes keep their real severity too (the audit judges by it)",
          all(i.get("was") in ("error", "warning") for c in soft for i in by[c]),
          [(c, i.get("was")) for c in soft for i in by[c]])
    # the audit must still FAIL an edit that adds a missing conversation while the original's hak is missing
    import contextlib
    import io
    import nwn_build
    hout = os.path.join(tmp, "hmod_an")
    os.makedirs(os.path.join(hout, "edits"), exist_ok=True)
    w(os.path.join(hout, "edits"), "h_npc.utc", n.write_gff(root(
        "UTC ", TemplateResRef=(R, "h_npc"), Tag=(X, "H_NPC"), FirstName=loc("N"), Conversation=(R, "no_such_conv"),
        ScriptDeath=(R, "no_such_script"), Appearance_Type=(WORD, 1))))
    with contextlib.redirect_stdout(io.StringIO()):
        log = nwn_build.build(hout, dict(delete=[], merge=[]), name="h_clean", verbose=False,
                              audit_kwargs=dict(compiler=h.NO_COMPILER))
    ref = {c["id"]: c for c in log["audit"]["checks"]}["references"]
    # the hak is found for the build (put in place after the analysis): the same findings, now errors again in the
    # clean module, are not "new" - a no-op build must not FAIL (a second adversarial pass)
    hmod2 = os.path.join(tmp, "hmod_found")
    import shutil
    shutil.copytree(mod, hmod2)
    w(hmod2, "h_miss.nss", '#include "h_noinc"\nvoid main() { }\n')
    w(hmod2, "h_miss.ncs", b"NCS V1.0B" + b"\x00" * 8)
    w(hmod2, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("H"), Mod_OnModLoad=(R, "h_load"),
                                            Mod_OnHeartbeat=(R, "h_miss"), Mod_Entry_Area=(R, "a1"),
                                            Mod_Area_list=(LST, []),
                                            Mod_HakList=(LST, [st(8, Mod_Hak=(X, "gonehak"))]))))
    fout = os.path.join(tmp, "hmod_found_an")
    h.analyse(hmod2, fout)
    hakdir = os.path.join(tmp, "foundhak")
    os.makedirs(hakdir)
    w(hakdir, "unrelated.2da", "2DA V2.0\n\n   A\n0  1\n")
    os.makedirs(os.path.join(tmp, "fuser", "hak"))
    h.pack_hak(hakdir, os.path.join(tmp, "fuser", "hak", "gonehak.hak"))
    with contextlib.redirect_stdout(io.StringIO()):
        flog = nwn_build.build(fout, dict(delete=[], merge=[]), name="f_clean", verbose=False,
                               audit_kwargs=dict(compiler=h.NO_COMPILER, nwn_user=os.path.join(tmp, "fuser")))
    fref = {c["id"]: c for c in flog["audit"]["checks"]}["references"]
    crep = __import__("json").load(open(os.path.join(fout, "build", "f_clean_analysis", "report.json"), encoding="utf-8"))
    check("(the clean analysis did find the hak)", not [i for i in crep["issues"] if i["category"] == "hak_not_loaded"])
    check("the hak found for the build: a build that changes nothing has no \"new\" findings",
          fref["status"] != "FAIL" and not [e for e in fref["evidence"] if e.startswith("NEW")], fref["evidence"][:3])
    check("hak missing in the original: an edit adding a missing conversation and script still FAILs the audit",
          ref["status"] == "FAIL" and any("no_such_conv" in e for e in ref["evidence"])
          and any("no_such_script" in e for e in ref["evidence"]), ref["evidence"][:3])

    capmod = os.path.join(tmp, "capmod")
    os.makedirs(capmod)
    w(capmod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("C"), Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    for k in range(9):
        w(capmod, f"cap{k}.utc", n.write_gff(root("UTC ", TemplateResRef=(R, f"Cap{k}"), Tag=(X, f"CAP{k}"),
                                                  FirstName=loc("C"), Appearance_Type=(WORD, 1))))
    rep4 = h.analyse(capmod, os.path.join(tmp, "capmod_an"))
    rc = [i for i in rep4["issues"] if i["category"] == "resref_case"]
    check("resrefs with capitals: the text names six, All places lists all nine with their files",
          rc and len(rc[0].get("places") or []) == 9 and rc[0]["places"][0].startswith("Cap0 - cap0.utc"),
          rc[0].get("places") if rc else None)


def runtime_named_string(tmp):
    """A tester's door script (2026-11-20): it stores each pusher's name as a string under IntToString(count) - "1",
    "2" ... - and reads GetLocalString(o, "1") above. Another object has an int variable "1" set in the toolset, so the
    read was a "variable type mismatch: only set as int". A write of the read's type under a run-time name that can
    be this name is a setter: no warning. A real mismatch (no such write) still warns."""
    from _gff import st, X, DW, I
    mod = os.path.join(tmp, "vmod")
    os.makedirs(mod)
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("V"), Mod_OnModLoad=(R, "v_door"),
                                          Mod_OnHeartbeat=(R, "v_real"), Mod_Entry_Area=(R, "a1"),
                                          Mod_Area_list=(LST, []))))
    w(mod, "v_door.nss", 'void main()\n{\n  object oUser = GetLastUsedBy();\n'
                         '  if ((GetName(oUser) != GetLocalString(OBJECT_SELF, "1")) && '
                         '(GetName(oUser) != GetLocalString(OBJECT_SELF, "2"))) {\n'
                         '    SetLocalInt(OBJECT_SELF, "Users", GetLocalInt(OBJECT_SELF, "Users") + 1);\n'
                         '    SetLocalString(OBJECT_SELF, IntToString(GetLocalInt(OBJECT_SELF, "Users")), '
                         'GetName(oUser));\n  }\n}\n')
    w(mod, "v_door.ncs", b"NCS V1.0B" + b"\x00" * 8)
    w(mod, "v_real.nss", 'void main()\n{\n  string s = GetLocalString(OBJECT_SELF, "v_mode");\n}\n')
    w(mod, "v_real.ncs", b"NCS V1.0B" + b"\x00" * 8)
    var = lambda nm: st(0, Name=(X, nm), Type=(DW, 1), Value=(I, 3))        # an int variable set in the toolset
    w(mod, "v_lookup.utw", n.write_gff(root("UTW ", TemplateResRef=(R, "v_lookup"), Tag=(X, "V_LOOKUP"),
                                            LocalizedName=loc("Lookup"), VarTable=(LST, [var("1"), var("v_mode")]))))
    rep = h.analyse(mod, os.path.join(tmp, "vmod_an"))
    mm = {i["label"]: i["severity"] for i in rep["issues"] if i["category"] == "variable_type_mismatch"}
    rows = {(v["name"], v["vtype"]): v for v in rep["var_audit"]["variables"]}
    one = rows.get(("1", "string"), {})
    check("a string read of \"1\" whose setter is SetLocalString(o, IntToString(n), ...) is no type mismatch",
          "1" not in mm and one.get("level") != "warning"
          and any("built at run time" in f["text"] and "v_door:6" in f["text"] for f in one.get("findings", [])),
          (mm, one.get("findings")))
    check("... nor is \"2\", which nothing else sets, a 'read but never set' warning",
          rows.get(("2", "string"), {}).get("level") != "warning", rows.get(("2", "string"), {}).get("findings"))
    check("a real mismatch (read as string, only set as int, no such write) still warns", mm.get("v_mode") == "warning",
          mm)
    check("... and its status says how it is set, not 'read, never set'", one.get("status") == "runtime_set", one.get("status"))
    # one IntToString write somewhere must not explain every numeric name in the module (an independent review):
    # another script's reads of numbers nothing sets keep their warnings; a delete is not a write
    mod2 = os.path.join(tmp, "vmod2")
    os.makedirs(mod2)
    w(mod2, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("V2"), Mod_OnModLoad=(R, "p_a"),
                                           Mod_OnHeartbeat=(R, "p_b"), Mod_OnClientEntr=(R, "p_c"),
                                           Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    w(mod2, "p_a.nss", 'void main() { SetLocalInt(GetModule(), IntToString(d6()), 1); }\n')
    w(mod2, "p_b.nss", 'void main()\n{\n  string s = GetLocalString(OBJECT_SELF, "7");\n'
                       '  int k = GetLocalInt(OBJECT_SELF, "42");\n}\n')
    w(mod2, "p_c.nss", 'void main()\n{\n  string s = GetLocalString(OBJECT_SELF, "3");\n'
                       '  SetLocalInt(OBJECT_SELF, "3", 1);\n  DeleteLocalString(OBJECT_SELF, IntToString(d4()));\n}\n')
    for nm in ("p_a", "p_b", "p_c"):
        w(mod2, nm + ".ncs", b"NCS V1.0B" + b"\x00" * 8)
    rep2 = h.analyse(mod2, os.path.join(tmp, "vmod2_an"))
    r2 = {(v["name"], v["vtype"]): (v["status"], v["level"]) for v in rep2["var_audit"]["variables"]}
    check("an IntToString write in another script does not explain numeric names read elsewhere (still warnings)",
          r2.get(("7", "string")) == ("read_never_set", "warning") and r2.get(("42", "int")) == ("read_never_set", "warning"),
          r2)
    check("a DeleteLocalString under a run-time name is not a setter: the real mismatch still warns",
          r2.get(("3", "string")) == ("type_mismatch", "warning"), r2.get(("3", "string")))
    # a library line whose name is `PREFIX + name` in one branch and anything in the other matches every name:
    # it must not turn a real type mismatch or a capital-letters twin elsewhere into a note
    mod3 = os.path.join(tmp, "vmod3")
    os.makedirs(mod3)
    w(mod3, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("V3"), Mod_OnModLoad=(R, "q_a"),
                                           Mod_OnHeartbeat=(R, "q_b"), Mod_Entry_Area=(R, "a1"),
                                           Mod_Area_list=(LST, []))))
    w(mod3, "q_a.nss", 'void Add(object o, string name, string entry)\n{\n  if (entry != "") name = "@set" + name;\n'
                       '  SetLocalInt(o, name + entry, 1);\n}\n'
                       'void main()\n{\n  Add(OBJECT_SELF, GetTag(OBJECT_SELF), "x");\n'
                       '  SetLocalString(GetModule(), "v_kind", "a");\n  SetLocalInt(GetModule(), "Hp_Limit", 3);\n}\n')
    w(mod3, "q_b.nss", 'void main()\n{\n  int a = GetLocalInt(GetModule(), "v_kind");\n'
                       '  int b = GetLocalInt(GetModule(), "HP_LIMIT");\n}\n')
    for nm in ("q_a", "q_b"):
        w(mod3, nm + ".ncs", b"NCS V1.0B" + b"\x00" * 8)
    rep3 = h.analyse(mod3, os.path.join(tmp, "vmod3_an"))
    r3 = {(v["name"], v["vtype"]): (v["status"], v["level"]) for v in rep3["var_audit"]["variables"]}
    check("a library write whose name can be anything does not hide a type mismatch in another script",
          r3.get(("v_kind", "int")) == ("type_mismatch", "warning"), r3.get(("v_kind", "int")))
    check("... nor a capital-letters twin", r3.get(("HP_LIMIT", "int")) == ("case_twin", "warning"),
          r3.get(("HP_LIMIT", "int")))
    import nwn_quests
    import re as _re
    lq = nwn_quests.QuestInference._loose
    got = [lq(p_, _re.compile(p_, _re.S)) for p_ in
           (".*", r"-?\d+", "(?:.*|@set.*).*", "(?:.*)(?:S(?:.*))", "X.*", "Q_.*", r"Q-?\d+", ".*_done")]
    check("a run-time name counts module-wide only with two or more fixed characters",
          got == [True, True, True, True, True, False, False, False], got)
    np = nwn_quests.QuestInference.name_pattern
    check("name patterns: IntToString(n) is a number only as one whole call",
          [np(x, {}) for x in ('IntToString(n)', '"Q" + IntToString(n)', 'GetStringLeft(IntToString(n), 1)',
                               'IntToString(n) == 1 ? "a" : GetTag(o)')] == [r"-?\d+", r"Q-?\d+", ".*", ".*"],
          [np(x, {}) for x in ('IntToString(n)', '"Q" + IntToString(n)', 'IntToString(n) == 1 ? "a" : GetTag(o)')])


def main():
    """Run every group of checks; returns the exit code (tests/_harness.summary)."""
    with h.tempdir("nwn_t1513_") as tmp:
        include_depth(tmp)
        portrait_rows(tmp)
        depth_lint_and_build(tmp)
        pinned_audit(tmp)
        copies_and_old_builds(tmp)
        hardening(tmp)
        runtime_named_string(tmp)
    return h.summary()


if __name__ == "__main__":
    sys.exit(main())
