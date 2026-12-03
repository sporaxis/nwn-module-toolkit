"""Testers' reports after 1.5.12 (Vault comments, 24 November - 1 December 2026):

  - "these files ARE in the module" (an include, a script, 73 conversations reported as not found): the search for
    a missing file outside what the game loads covers scripts, includes and conversations, looks in another module
    file beside the one read, and the analysis records which module file it read so the Overview can say when that
    file has been saved again since;
  - portraits whose pictures are named po_<name>_<size> while the 2da row has no underscore at its end: a note that
    says what differs, not "missing";
  - an item's properties in words in its side panel.

Run alone: python tests/test_testers_1514.py (ends "N/M checks passed").
"""
import _harness as h  # noqa: F401 - first: isolates the workspace and the compiler before toolkit modules load
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nwnlib as n  # noqa: E402
from _harness import check  # noqa: E402
from _gff import root, loc, w, R, LST, st, B, WORD, item_fields, X  # noqa: E402

NCS = b"NCS V1.0B" + b"\x00\x00\x00\x00\x0d"      # a well-formed empty compiled script (header + its own size)


def _pack(folder, out, ftype="MOD "):
    """Pack every file of `folder` into the ERF `out` (V1.0, as the toolset writes a .mod)."""
    import struct
    rev = {v: k for k, v in n.RESTYPES.items()}
    files = sorted(os.listdir(folder))
    keys, res, blob = b"", b"", b""
    off = 160 + 24 * len(files) + 8 * len(files)
    for i, fn in enumerate(files):
        name, ext = fn.rsplit(".", 1)
        data = open(os.path.join(folder, fn), "rb").read()
        keys += name.encode("ascii").ljust(16, b"\0") + struct.pack("<IHH", i, rev[ext], 0)
        res += struct.pack("<II", off + len(blob), len(data))
        blob += data
    hdr = ftype.encode() + b"V1.0" + struct.pack("<9I", 0, 0, len(files), 160, 160, 160 + 24 * len(files), 126, 1, 0xFFFFFFFF)
    with open(out, "wb") as fh:
        fh.write(hdr.ljust(160, b"\0") + keys + res + blob)


def found_elsewhere(tmp):
    """A script, an include and a conversation the analysed .mod lacks but a newer copy beside it has."""
    import nwn_index
    mods = os.path.join(tmp, "modules")
    src = os.path.join(tmp, "src")
    os.makedirs(mods); os.makedirs(src)
    w(src, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("Terror"), Mod_OnModLoad=(R, "mastercheck"),
                                          Mod_OnHeartbeat=(R, "pc_wand"), Mod_Entry_Area=(R, "a1"),
                                          Mod_Area_list=(LST, []))))
    w(src, "mastercheck.nss", '#include "0i_actions"\nvoid main() { Act(); }\n')
    w(src, "pc_wand.nss", 'void main() { ExecuteScript("bk_sleep", OBJECT_SELF);\n'
                          '  ActionStartConversation(OBJECT_SELF, "con_adria"); }\n')
    for s_ in ("mastercheck", "pc_wand"):
        w(src, s_ + ".ncs", NCS)
    old = os.path.join(mods, "Terror.mod")
    _pack(src, old)
    # the copy the builder is really working on: saved under another name, with the three files added
    w(src, "0i_actions.nss", "void Act() { }\n")
    w(src, "bk_sleep.nss", "void main() { }\n")
    w(src, "bk_sleep.ncs", NCS)
    w(src, "con_adria.dlg", n.write_gff(root("DLG ", EntryList=(LST, []), ReplyList=(LST, []), StartingList=(LST, []))))
    _pack(src, os.path.join(mods, "Terror v2.mod"))
    _pack(src, os.path.join(mods, "Other.mod"))            # another name: never opened
    an = os.path.join(tmp, "terror_an")
    rep = h.analyse(old, an)
    by = {}
    for i in rep["issues"]:
        by.setdefault(i["category"], []).append(i)
    inc = [i for i in by.get("missing_include", []) if "0i_actions" in i["detail"]]
    scr = [i for i in by.get("missing_script", []) if i["node"] == "script:bk_sleep"]
    dlg = [i for i in by.get("missing_conversation", []) if i["node"] == "dlg:con_adria"]
    check("a missing include is still an error, and says another module file beside this one has it",
          inc and inc[0]["severity"] == "error" and "Found elsewhere" in inc[0]["detail"]
          and "'Terror v2.mod'" in inc[0]["detail"], inc)
    check("... so does a missing script", scr and "'Terror v2.mod'" in scr[0]["detail"]
          and scr[0].get("elsewhere"), scr)
    check("... and a missing conversation", dlg and "'Terror v2.mod'" in dlg[0]["detail"], dlg)
    check("a module file with an unrelated name is not opened for the search",
          not any("Other.mod" in i["detail"] for i in rep["issues"]))
    check("every such issue still has its How to fix", all(i.get("fix") for i in inc + scr + dlg))
    mf = rep.get("module_file") or {}
    check("the report says which module file was read, with its size and time",
          mf.get("path") == os.path.abspath(old) and mf.get("size") == os.path.getsize(old) and mf.get("mtime"), mf)
    same = nwn_index.module_changed(mf)
    check("module file untouched since the analysis: not changed", same and not same["changed"] and not same["gone"], same)
    shutil.copyfile(os.path.join(mods, "Terror v2.mod"), old)       # the builder saves the module again
    os.utime(old, (time.time() + 120, time.time() + 120))
    ch = nwn_index.module_changed(mf)
    check("saved again since: changed, with both times", ch and ch["changed"] and ch["read_saved"] and ch["now_saved"], ch)
    import nwn_dashboard as D
    live = D._module_file_now(an)
    check("the dashboard's version call carries it (Overview: 'saved again after this analysis')",
          live and live["changed"], live)
    os.remove(old)
    gone = nwn_index.module_changed(mf)
    check("module file gone: said so, never raised", gone and gone["gone"] and not gone["changed"], gone)
    check("no stamp (a module folder, an older analysis): no notice", nwn_index.module_changed({}) is None
          and nwn_index.module_stamp(src) == {} and D._module_file_now(os.path.join(tmp, "nowhere")) is None)
    # a module folder with nothing missing elsewhere: no text added, nothing raised
    import nwn_analysis
    iss = [dict(category="missing_script", node="script:zz", detail="Script 'zz' not found in module; 1 place")]
    check("nothing found elsewhere: the issue is left exactly as it was",
          nwn_analysis.add_found_elsewhere(iss, {"other.nss": ["x"]}) == 0 and "elsewhere" not in iss[0]
          and nwn_analysis.add_found_elsewhere(iss, {}) == 0)
    html = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard.html"),
                encoding="utf-8").read()
    check("the Overview shows the notice and its Analyse again button", "saved again after this analysis" in html
          and 'id="reana2"' in html and '"#reana2"' in html)


def portrait_underscore(tmp):
    """Rows whose pictures exist as po_<name>_<size>: a note; rows with no picture at all: still the warning."""
    mod = os.path.join(tmp, "pmod")
    os.makedirs(mod)
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("P"), Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    w(mod, "portraits.2da", "2DA V2.0\n\n   BaseResRef Sex Race\n0 plc_fish01 4 ****\n1 plc_fish02 4 ****\n"
                            "2 nopic 4 ****\n3 good_ 4 ****\n")
    px = bytes([0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 24, 0x20, 0, 0, 0])
    for nm in ("po_plc_fish01_m", "po_plc_fish01_s", "po_plc_fish02_t", "po_good_m"):
        w(mod, nm + ".tga", px)
    rep = h.analyse(mod, os.path.join(tmp, "pmod_an"))
    pf = [i for i in rep["issues"] if i["category"] == "portrait_files"]
    pu = [i for i in rep["issues"] if i["category"] == "portrait_underscore"]
    check("pictures named po_<name>_<size> for a row without the underscore: one finding of its own naming both "
          "rows, the picture found and the name looked for",
          len(pu) == 1 and pu[0]["severity"] == "warning" and "2 portrait row(s)" in pu[0]["detail"]
          and "po_plc_fish01_m found, po_plc_fish01m looked for" in pu[0]["detail"]
          and "po_plc_fish02_t found" in pu[0]["detail"] and len(pu[0]["places"]) == 2, pu)
    check("a row with no picture at all is still 'missing', and only that row",
          len(pf) == 1 and pf[0]["severity"] == "warning" and "1 portrait row(s)" in pf[0]["detail"]
          and "nopic" in pf[0]["detail"] and "plc_fish" not in pf[0]["detail"], pf)
    check("each has its own How to fix", pu[0].get("fix", "").startswith("Add the underscore")
          and pf[0].get("fix", "").startswith("Add the po_"), (pu[0].get("fix"), pf[0].get("fix")))
    # the audit counts "no picture" rows from portrait_files only: an edit that adds rows without pictures is not
    # covered by the underscore rows (an adversarial pass)
    import re as _re
    import nwn_audit
    check("the audit counts each of the two findings on its own (different categories, never one allowance)",
          _re.search(nwn_audit.COUNTED["portrait_files"], pf[0]["detail"]).group(1) == "1"
          and _re.search(nwn_audit.COUNTED["portrait_underscore"], pu[0]["detail"]).group(1) == "2"
          and pf[0]["category"] != pu[0]["category"])


def item_properties(tmp):
    """An item's properties in words, from the 2da tables and the talk table the analysis used."""
    import nwn_itemprops as ip

    class Res:
        """Stands in for nwn_minimap.Resources: the tables a property lookup needs."""
        T = {"itempropdef": "2DA V2.0\n\n  Name Label SubTypeResRef Cost CostTableResRef Param1ResRef GameStrRef\n"
                            "0 100 Ability IPRP_ABILITIES 1 1 **** 200\n"
                            "1 101 Light **** 1 **** 9 ****\n"
                            "2 **** OnlyLabel **** 0 **** **** ****\n",
             "iprp_abilities": "2DA V2.0\n\n  Name Label\n0 300 Str\n1 301 Dex\n",
             "iprp_costtable": "2DA V2.0\n\n  Name Label ClientLoad\n0 **** none 0\n1 IPRP_BONUSCOST Bonus 0\n",
             "iprp_bonuscost": "2DA V2.0\n\n  Name Label Cost\n0 **** Random 0\n1 401 Plus1 1\n2 402 Plus2 2\n",
             "iprp_paramtable": "2DA V2.0\n\n  Name Lable TableResRef\n" + "".join(f"{i} **** x ****\n" for i in range(9))
                                + "9 500 Color IPRP_COLOR\n",
             "iprp_color": "2DA V2.0\n\n  Name Label\n0 600 Blue\n1 **** Bright_Red\n"}

        def read(self, name, exts):
            t = self.T.get(name)
            return (t.encode() if t else None), (None if t else "not found")

    class Tlk:
        base, custom = True, None
        S = {100: "Ability (toolset)", 200: "Enhanced Ability", 300: "Strength", 301: "Dexterity", 401: "+1", 402: "+2",
             101: "Light", 500: "Colour", 600: "Blue"}

        def get(self, ref):
            return self.S.get(ref, "")

    nm = ip.Namer(Res(), Tlk())
    check("a property with a subtype and a value: the game's wording, the subtype and the amount",
          nm.describe(dict(PropertyName="0", Subtype="1", CostTable="1", CostValue="2", Param1="255", Param1Value="0"))
          == "Enhanced Ability: Dexterity +2")
    check("a property with a parameter: its text; a parameter row without text: its label",
          nm.describe(dict(PropertyName=1, Subtype=0, CostTable=0, CostValue=0, Param1=9, Param1Value=0)) == "Light: Blue"
          and nm.describe(dict(PropertyName=1, Subtype=0, CostTable=0, CostValue=0, Param1=9, Param1Value=1))
          == "Light: Bright Red")
    check("no talk-table text: the row's label", nm.describe(dict(PropertyName=2, Param1=255)) == "OnlyLabel")
    check("a row the table doesn't have, or damaged numbers: shown by number, never raised",
          nm.describe(dict(PropertyName=77, Subtype=3, CostValue=5, Param1=255)) == "property 77, subtype 3, value 5"
          and nm.describe(dict(PropertyName="x")) == "property ?" and nm.describe({}) == "property ?")
    none = ip.Namer(ip._NoResources(), None)
    check("no tables at all (no game folder): numbers",
          none.describe(dict(PropertyName=6, Subtype=0, CostValue=3, Param1=255)) == "property 6, subtype 0, value 3"
          and none.describe(dict(PropertyName=0, Subtype=0, CostValue=0, Param1=255)) == "property 0, subtype 0, value 0"
          and none.describe(None) == "property ?")
    check("a property without a Subtype field, or whose kind has no cost table: no stray words",
          nm.describe(dict(PropertyName=0, CostValue=1, Param1=255)) == "Enhanced Ability: +1"
          and nm.describe(dict(PropertyName=1, CostTable=1, CostValue=2, Param1=255)) == "Light")
    rows = [("PropertiesList[1]/PropertyName", "PropertyName", "word", "1"),
            ("PropertiesList[0]/PropertyName", "PropertyName", "word", "0"),
            ("PropertiesList[0]/Subtype", "Subtype", "word", "1"),
            ("ItemList[0]/PropertiesList[0]/PropertyName", "PropertyName", "word", "2"),
            ("Tag", "Tag", "exostring", "t")]
    got = ip.from_fields(rows)
    check("an item's own properties in list order; an item inside it keeps its own",
          got == [{"PropertyName": "0", "Subtype": "1"}, {"PropertyName": "1"}], got)
    check("an item worn by a placed creature: read under its own path",
          ip.from_fields([("Creature List[2]/Equip_ItemList[0]/PropertiesList[0]/PropertyName", "PropertyName", "word", "2")],
                         "Creature List[2]/Equip_ItemList[0]/") == [{"PropertyName": "2"}])
    # through a real analysis: custom tables in the module, the item's side panel lists the properties
    mod = os.path.join(tmp, "imod")
    os.makedirs(mod)
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("I"), Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    for nm_, txt in Res.T.items():
        w(mod, nm_ + ".2da", txt)
    f = item_fields("smoky", "smoky", "Smoky")
    f["PropertiesList"] = (LST, [st(0, PropertyName=(WORD, 0), Subtype=(WORD, 0), CostTable=(B, 1), CostValue=(WORD, 1),
                                    Param1=(B, 255), Param1Value=(B, 0)),
                                 st(0, PropertyName=(WORD, 2), Subtype=(WORD, 0), CostTable=(B, 0), CostValue=(WORD, 0),
                                    Param1=(B, 255), Param1Value=(B, 0))])
    w(mod, "smoky.uti", n.write_gff(root("UTI ", **f)))
    an = os.path.join(tmp, "imod_an")
    h.analyse(mod, an)
    import nwn_dashboard as D
    os.environ["NWN_WORKSPACE"] = tmp
    db = n.sqlite_ro(os.path.join(an, "index.sqlite"))
    try:
        import nwn_analysis
        det = nwn_analysis.object_details(db, nwn_analysis.Graph(db), "bp:smoky.uti")
    finally:
        db.close()
    props = [p for p in det["props"] if p[0] == "Item properties"]
    check("the item's side panel lists each property in words (labels when no talk table is loaded)",
          [p[2] for p in props] == ["Ability: Str Plus1", "OnlyLabel"] and [p[1] for p in props] == ["1", "2"], props)
    check("the count line is still there", ["Lists", "Item properties", "2"] in det["props"], det["props"])


def hardening(tmp):
    """Findings of the independent review and the adversarial pass on the changes above."""
    import contextlib
    import io
    import struct
    import nwn_analysis
    import nwn_build
    import nwn_index
    import nwn_sheets
    # 1. a build that changes nothing must pass its audit when a copy beside the original holds the missing include
    #    (the clean build is a folder elsewhere: no "Found elsewhere" there)
    mods, src = os.path.join(tmp, "modules"), os.path.join(tmp, "src")
    os.makedirs(mods); os.makedirs(src)
    w(src, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("Terror"), Mod_OnModLoad=(R, "mastercheck"),
                                          Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    w(src, "mastercheck.nss", '#include "0i_actions"\nvoid main() { }\n')
    w(src, "mastercheck.ncs", NCS)
    old = os.path.join(mods, "Terror.mod")
    _pack(src, old)
    w(src, "0i_actions.nss", "void Act() { }\n")
    _pack(src, os.path.join(mods, "Terror backup.mod"))
    an = os.path.join(tmp, "an")
    rep = h.analyse(old, an)
    inc = [i for i in rep["issues"] if i["category"] == "missing_include"]
    check("(setup) the include is found in the copy beside the module", inc and inc[0].get("elsewhere"), inc)
    comp = h.fake_compiler(os.path.join(tmp, "fc"))
    with contextlib.redirect_stdout(io.StringIO()):
        log = nwn_build.build(an, dict(delete=[], merge=[]), name="t_clean", verbose=False,
                              audit_kwargs=dict(compiler=comp))
    ref = {c["id"]: c for c in log["audit"]["checks"]}["references"]
    check("a build that changes nothing is not failed for a 'new' missing include (the tail is not part of the issue)",
          ref["status"] != "FAIL" and not any("NEW error" in e for e in ref["evidence"]), ref)
    # 2. by-design ticks: made before the tail existed, with it, and after the other file went or was renamed
    plain = '#include "0i_actions" not found in module (line 1)'
    tailed = plain + ". Found elsewhere: another module file in the same folder, 'Terror backup.mod' - is that the one?"
    other = plain + ". Found elsewhere: another module file in the same folder, 'T2.mod' - is that the one?"
    check("an accepted missing include still matches with the tail added, gone or changed",
          nwn_sheets.sig_matches(nwn_sheets.issue_sig(plain), tailed)
          and nwn_sheets.sig_matches(nwn_sheets.issue_sig(tailed), plain)
          and nwn_sheets.sig_matches(nwn_sheets.issue_sig(tailed), other)
          and not nwn_sheets.sig_matches(nwn_sheets.issue_sig(plain), plain.replace("0i_actions", "other")))
    html = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard.html"),
                encoding="utf-8").read()
    check("the page's own signature drops the tail the same way", r'replace(/\. Found elsewhere: [\s\S]*$/, "")' in html
          and "maskLibs(noElsewhere(i.detail)" in html and "maskLibs(noElsewhere(s)" in html)
    # 3. the fix says what to do about the place; the step is safe to repeat and on odd input
    check("How to fix starts with what to do about the place found", inc[0]["fix"].startswith("Check which module file"),
          inc[0]["fix"])
    again = [dict(inc[0])]
    check("running the step twice adds nothing; a damaged record is ignored, never raised",
          nwn_analysis.add_found_elsewhere(again, {"0i_actions.nss": ["x"]}) == 0 and again[0]["detail"] == inc[0]["detail"]
          and nwn_analysis.add_found_elsewhere([dict(category="missing_script", node="script:a", detail="d")], [1]) == 0
          and nwn_analysis.add_found_elsewhere([dict(category="missing_script", node="script:a", detail="d")],
                                               {"a.nss": 5}) == 0)
    t0 = [dict(category="missing_script", node="script:a", detail="Script 'a' not found in module; used by 1 place(s): x",
               fix="Clear the slot.")]
    nwn_analysis.add_found_elsewhere(t0, {"a.ncs": ["the toolset's working folder temp0 (not saved into the .mod yet)"]})
    check("found in the toolset's working folder: save the module first",
          t0[0]["fix"].startswith("Save the module in the toolset") and t0[0]["fix"].endswith("Otherwise: clear the slot."), t0)
    # 4. the scan of other files: names only, no links, no absurd tables, newest first, damaged files don't use the cap
    sparse = os.path.join(tmp, "sparse.mod")
    with open(sparse, "wb") as fh:
        fh.write((b"MOD V1.0" + struct.pack("<9I", 0, 0, 4000000, 160, 160, 160 + 24 * 4000000, 0, 0, 0)).ljust(160, b"\0"))
        fh.truncate(160 + 32 * 4000000)
    check("a file claiming millions of entries is passed over (not read into memory)", n.erf_names(sparse) is None
          and n.erf_names(sparse, cap=10 ** 9) is not None)
    check("names of a real file; nothing for junk, a folder or a missing file",
          "0i_actions.nss" in n.erf_names(os.path.join(mods, "Terror backup.mod")) and n.erf_names(__file__) is None
          and n.erf_names(tmp) is None and n.erf_names(os.path.join(tmp, "none.mod")) is None)
    link = os.path.join(tmp, "link.mod")
    try:
        os.symlink(os.path.join(mods, "Terror backup.mod"), link)
        check("a symbolic link is not followed", n.erf_names(link) is None)
    except (OSError, NotImplementedError, AttributeError):
        h.skip("a symbolic link is not followed", "this system can't make symbolic links here")
    mods2 = os.path.join(tmp, "modules2")
    os.makedirs(mods2)
    shutil.copyfile(old, os.path.join(mods2, "Terror.mod"))
    for k in range(14):                                   # junk that sorts first must not use up the cap
        w(mods2, f"Terror {k:02d}.BackupMod", b"junk")
    for k in range(13):                                   # 13 real older copies without the file, then the newest with it
        shutil.copyfile(old, os.path.join(mods2, f"Terror old{k:02d}.mod"))
        os.utime(os.path.join(mods2, f"Terror old{k:02d}.mod"), (1000000 + k, 1000000 + k))
    shutil.copyfile(os.path.join(mods, "Terror backup.mod"), os.path.join(mods2, "Terror zz newest.mod"))
    rep2 = h.analyse(os.path.join(mods2, "Terror.mod"), os.path.join(tmp, "an2"))
    inc2 = [i for i in rep2["issues"] if i["category"] == "missing_include"]
    check("many backups: the newest copies are read first, damaged ones don't count",
          inc2 and "'Terror zz newest.mod'" in inc2[0]["detail"], inc2)
    # 5. a name that can't be written as text never stops the report being written
    check("a file name with bytes that aren't text is shown with '?'", n.shown_name("Terror\udcff.mod") == "Terror?.mod")
    if os.name != "nt":
        mods3 = os.path.join(tmp, "modules3")
        os.makedirs(mods3)
        shutil.copyfile(old, os.path.join(mods3, "Terror.mod"))
        try:
            shutil.copyfile(os.path.join(mods, "Terror backup.mod"), os.path.join(os.fsencode(mods3), b"Terror\xff.mod"))
            rep3 = h.analyse(os.path.join(mods3, "Terror.mod"), os.path.join(tmp, "an3"))
            with open(os.path.join(tmp, "an3", "report.json"), encoding="utf-8") as fh:
                ok = json.load(fh)
            inc3 = [i for i in rep3["issues"] if i["category"] == "missing_include"]
            check("... and the analysis finishes with a readable report naming it",
                  ok.get("issues") and inc3 and "Terror?.mod" in inc3[0]["detail"], inc3)
        except OSError:
            h.skip("... and the analysis finishes with a readable report naming it", "this file system refuses the name")
    check("no half-written report is left behind", not os.path.exists(os.path.join(an, "report.json.tmp")))
    # 6. the module stamp: exact time, odd values never raise
    st_ = nwn_index.module_stamp(old)
    check("the stamp keeps the exact time", "mtime_ns" in st_ and nwn_index.module_stamp(None) == {})
    os.utime(old, ns=(st_["mtime_ns"] + 5000, st_["mtime_ns"] + 5000))        # saved again within the same second
    check("saved again within the same second, same size: seen", nwn_index.module_changed(st_)["changed"])
    check("an older stamp without the exact time still compares by the second",
          nwn_index.module_changed(dict(path=old, mtime=st_["mtime"], size=st_["size"]))["changed"] is False)
    check("damaged stamps: no notice or an empty time, never raised",
          nwn_index.module_changed(dict(path=old, mtime="abc", size=1))["read_saved"] == ""
          and nwn_index.module_changed(dict(path=5)) is None and nwn_index.module_changed([1]) is None
          and nwn_index.module_changed(dict(path=old, mtime=None, size=None))["read_saved"] == "")
    # 7. item property names are kept per analysis: the second panel opens no file
    import nwn_itemprops as ip
    mod = os.path.join(tmp, "imod")
    os.makedirs(mod)
    w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("I"), Mod_Entry_Area=(R, "a1"), Mod_Area_list=(LST, []))))
    w(mod, "itempropdef.2da", "2DA V2.0\n\n  Name Label SubTypeResRef Cost CostTableResRef Param1ResRef GameStrRef\n"
                              "0 **** Keen **** 1 **** **** ****\n")
    ian = os.path.join(tmp, "imod_an")
    h.analyse(mod, ian)
    db = n.sqlite_ro(os.path.join(ian, "index.sqlite"))
    try:
        ip._CACHE.clear()
        first = ip.describe_all(db, [dict(PropertyName=0, Param1=255)])
        nm = next(iter(ip._CACHE.values()))
        opened = []
        real = nm.res.read
        nm.res.read = lambda name, exts: (opened.append(name), real(name, exts))[1]
        second = ip.describe_all(db, [dict(PropertyName=0, Param1=255)])
        check("the second look-up reads no file, gives the same words, and leaves nothing open",
              first == second == ["Keen"] and opened == [] and nm.res.db is None and nm.res._res is None,
              (first, second, opened))
    finally:
        db.close()


def second_pass(tmp):
    """Findings of the second adversarial pass, on the fixes themselves."""
    import contextlib
    import io
    import nwn_analysis
    import nwn_audit
    import nwn_build
    import nwn_index
    import nwn_itemprops as ip
    px = bytes([0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 24, 0x20, 0, 0, 0])

    def pmod(name, rows, pics):
        mod = os.path.join(tmp, name)
        os.makedirs(mod)
        w(mod, "module.ifo", n.write_gff(root("IFO ", Mod_Name=loc("P"), Mod_Entry_Area=(R, "a1"),
                                              Mod_Area_list=(LST, []))))
        w(mod, "portraits.2da", "2DA V2.0\n\n   BaseResRef Sex Race\n" +
          "".join(f"{k} {b} 4 ****\n" for k, b in enumerate(rows)))
        for nm in pics:
            w(mod, nm + ".tga", px)
        return mod
    # 1. underscore rows are counted, like "no picture" rows: fixing one of two is not a new warning, adding one is
    one = dict(category="portrait_underscore", node="2da:portraits", label="portraits.2da", severity="warning",
               detail="1 portrait row(s) name pictures that exist only with an underscore before the size letter (e.g. x)")
    check("the audit counts underscore rows", "portrait_underscore" in nwn_audit.COUNTED
          and re.search(nwn_audit.COUNTED["portrait_underscore"], one["detail"]).group(1) == "1")
    mod = pmod("pm1", ["fish01", "fish02"], ["po_fish01_m", "po_fish02_m"])
    an = os.path.join(tmp, "pm1_an")
    rep = h.analyse(mod, an)
    check("the report carries the portrait rules marker a build needs", rep.get("portrait_rules") == 2)
    import nwn_edit
    nwn_edit.save_text(an, "portraits.2da", "2DA V2.0\n\n   BaseResRef Sex Race\n0 fish01_ 4 ****\n1 fish02 4 ****\n")
    comp = h.fake_compiler(os.path.join(tmp, "fc1"))
    with contextlib.redirect_stdout(io.StringIO()):
        log = nwn_build.build(an, dict(delete=[], merge=[]), name="p_clean", verbose=False,
                              audit_kwargs=dict(compiler=comp))
    ref = {c["id"]: c for c in log["audit"]["checks"]}["references"]
    check("an edit that fixes one of two underscore rows is not a 'new' warning",
          not any("NEW warning" in e and "portrait" in e for e in ref["evidence"]), ref)
    # ... and an analysis from before the rule is sent back to Analyse again, never compared
    with open(os.path.join(an, "report.json"), encoding="utf-8") as fh:
        old_rep = json.load(fh)
    old_rep.pop("portrait_rules")
    with open(os.path.join(an, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(old_rep, fh)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            nwn_build.build(an, dict(delete=[], merge=[]), name="p_clean2", verbose=False, audit_kwargs=dict(compiler=comp))
        refused = ""
    except ValueError as ex:
        refused = str(ex)
    check("a build from an analysis made before the portrait rule asks for Analyse again",
          "portrait checks differ" in refused and "Analyse again" in refused, refused)
    # 2. with a listed hak not loaded the real picture may be in it: no underscore warning, the note says so
    mod2 = pmod("pm2", ["fish"], ["po_fish_m"])
    ifo = n.read_gff(open(os.path.join(mod2, "module.ifo"), "rb").read())
    ifo.set("Mod_HakList", LST, [st(8, Mod_Hak=(X, "not_here"))])
    w(mod2, "module.ifo", n.write_gff(ifo))
    rep2 = h.analyse(mod2, os.path.join(tmp, "pm2_an"))
    cats = [(i["category"], i["severity"]) for i in rep2["issues"] if i["category"].startswith("portrait_")]
    check("a listed hak not loaded: the row is a 'no picture' note naming the hak, not an underscore warning",
          cats == [("portrait_files", "info")], cats)
    # 3. report.json is always written beside and moved (the later rewrite too); a refused move falls back, whole
    src = open(nwn_analysis.__file__, encoding="utf-8").read()
    check("every write of report.json goes through the one safe writer",
          src.count('"report.json"), "w"') == 0 and src.count("write_report(out_dir, report)") >= 2)
    wd = os.path.join(tmp, "wr")
    os.makedirs(wd)
    nwn_analysis.write_report(wd, {"a": "x\udcff"})
    check("a character that can't be written becomes '?', the JSON stays whole, nothing is left beside it",
          json.load(open(os.path.join(wd, "report.json"), encoding="utf-8")) == {"a": "x?"}
          and not os.path.exists(os.path.join(wd, "report.json.tmp")))
    real_replace, real_sleep = os.replace, nwn_analysis.time.sleep
    calls = []
    try:
        os.replace = lambda a, b: (calls.append(1), (_ for _ in ()).throw(PermissionError("in use")))[1]
        nwn_analysis.time.sleep = lambda s_: None
        nwn_analysis.write_report(wd, {"b": 2})
    finally:
        os.replace, nwn_analysis.time.sleep = real_replace, real_sleep
    check("the move refused (Windows: the file is open elsewhere): tried again, then written in place, complete",
          len(calls) == 10 and json.load(open(os.path.join(wd, "report.json"), encoding="utf-8")) == {"b": 2}
          and not os.path.exists(os.path.join(wd, "report.json.tmp")), calls)
    # 4. item property names: a table that could not be read just now is asked for again; one look-up at a time
    class Flaky:
        up = False

        def read(self, name, exts):
            if not self.up:
                raise OSError("away")
            return (b"2DA V2.0\n\n  Name Label\n0 **** Keen\n" if name == "itempropdef" else None), None
    fl = Flaky()
    nm = ip.Namer(fl, None)
    a1 = nm.describe(dict(PropertyName=0, Param1=255))
    fl.up = True
    check("a table unreadable a moment ago is read once it is back (not remembered as missing)",
          a1 == "property 0" and nm.describe(dict(PropertyName=0, Param1=255)) == "Keen")
    check("look-ups are serialised by a lock of their own", hasattr(ip, "_CACHE_LOCK") and "_CACHE_LOCK" in
          open(ip.__file__, encoding="utf-8").read().split("def describe_all")[1].split("def _describe_all")[0])
    # 5. the stamp: a file restored with its time cut to whole seconds is not "saved again"
    f = os.path.join(tmp, "m.mod")
    w(f, "", b"") if False else open(f, "wb").write(b"x" * 10)
    os.utime(f, ns=(1700000000123456789, 1700000000123456789))
    stamp = nwn_index.module_stamp(f)
    os.utime(f, ns=(1700000000000000000, 1700000000000000000))
    check("same size, same second, the fraction lost (a zip, a FAT disk): unchanged",
          nwn_index.module_changed(stamp)["changed"] is False)
    os.utime(f, ns=(1700000001000000000, 1700000001000000000))
    check("a second later: changed", nwn_index.module_changed(stamp)["changed"] is True)
    odd = dict(stamp, mtime_ns=None)
    os.utime(f, (stamp["mtime"], stamp["mtime"]))
    check("a stamp whose exact time is not a number falls back to the second",
          nwn_index.module_changed(odd)["changed"] is False and nwn_index.module_changed(dict(stamp, mtime_ns=1.5))["changed"] is False)
    # 6. advice by kind of place: the first place that has any; a hak called temp0 is a hak; no doubled "Otherwise"
    adv = nwn_analysis._elsewhere_advice
    check("advice follows the kind of place, not words in a file name",
          adv(["a loaded file is named 'x.dlg' - almost the same name",
               "the toolset's working folder temp0 (not saved into the .mod yet)"]).startswith("Save the module")
          and adv(["hak 'temp0.hak', which module.ifo does not list"]).startswith("Add that hak")
          and adv(["another module file in the same folder, 'the development folder.mod' - is that the one open in the toolset?"]).startswith("Check which")
          and adv(["nothing known"]) == "")
    c = [dict(category="missing_conversation", node="dlg:c", detail="Conversation 'c' not found; used by x",
              fix="Otherwise create the conversation 'c'.")]
    nwn_analysis.add_found_elsewhere(c, {"c.dlg": ["the development folder (only on this computer - players don't have it)"]})
    check("the old advice follows once, without a doubled 'Otherwise'",
          c[0]["fix"].count("Otherwise") == 1 and c[0]["fix"].endswith("Otherwise: create the conversation 'c'."), c[0]["fix"])
    # 7. the audit drops the tail only where it is written; the names reader refuses what the full reader refuses
    check("the tail is cut for the missing-file categories only", "missing_include" in nwn_audit.ELSEWHERE_CATS
          and "unknown_tag" not in nwn_audit.ELSEWHERE_CATS and "resource_conflict" not in nwn_audit.ELSEWHERE_CATS)
    import struct
    bad = os.path.join(tmp, "bad.hak")
    with open(bad, "wb") as fh:                      # key table fits, resource table is past the end of the file
        fh.write((b"HAK V1.0" + struct.pack("<9I", 0, 0, 1, 160, 160, 9999, 0, 0, 0)).ljust(160, b"\0"))
        fh.write(b"x".ljust(16, b"\0") + struct.pack("<IHH", 0, 2009, 0))
    try:
        n.Erf(bad)
        full = "read"
    except ValueError:
        full = "refused"
    check("a file the full reader refuses gives no names either", full == "refused" and n.erf_names(bad) is None)
    check("a damaged found-elsewhere record is an empty one",
          nwn_analysis.found_elsewhere_all({"found_elsewhere": 5}) == {} and nwn_analysis.found_elsewhere_all({"found_elsewhere": "[1]"}) == {})


if __name__ == "__main__":
    import tempfile
    for fn in (found_elsewhere, portrait_underscore, item_properties, hardening, second_pass):
        t = tempfile.mkdtemp(prefix="t1514_")
        try:
            fn(t)
        finally:
            shutil.rmtree(t, ignore_errors=True)
    sys.exit(h.summary())
