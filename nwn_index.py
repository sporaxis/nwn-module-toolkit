"""
nwn_index.py - Phase 1: read every file in a NWN:EE module and build a searchable
SQLite index plus a dependency graph.

Why this exists
---------------
Every later step (nwn_analysis, impact, duplicates, safe-delete, build, audit, dashboard, nwn_facts) asks questions
such as "who uses script X?" or "which hak provides file Y?". Parsing the binary module files for every question
would be slow, so this module reads everything once and stores what it found in one SQLite file.

Usage (normally run through nwn_analyse.py):
    python nwn_index.py <module folder or .mod> [--hak X.hak ...] [--override DIR]
                        [--tlk dialog.tlk] [--out OUTPUT_DIR] [--no-json]

Read-only: nothing in the module folder is modified. The module, its haks, override folders, talk tables and the
game install are only opened for reading. Everything is written inside OUTPUT_DIR.

Outputs (in OUTPUT_DIR):
    index.sqlite        every file, every field, objects, scripts, quests, 2da rows,
                        and the dependency graph (nodes + edges). A fresh run deletes and recreates it.
    index.state         checkpoint of a time-boxed run (see "Checkpoint / resume"); removed when the index finishes
    json/               each GFF file as nwn_gff-compatible JSON (for reading/diffing); when several sources carry
                        the same file, the copy the game uses (first-listed hak > module > override)
    conversations/      each .dlg rendered as a readable Markdown tree (same rule for copies)

Main entry points
-----------------
    run_index(module_path, haks, overrides, ...)  -> OUTPUT_DIR when finished, None when checkpointed (call again)
    Indexer                                       the reader itself (one per run)
    find_haks / find_tlks / default_hak_dirs      locate the haks and talk tables the module asks for
    CARRIER_KINDS / REFERENCE_KINDS / SOFT_KINDS  edge kind groups (the first two are used by nwn_analysis)

Sources and priority
--------------------
Each folder or archive that is read becomes one row of `sources`:
    kind "module"    priority 0        the module folder or .mod
    kind "hak"       priority 1, 2 ... in module.ifo order; haks passed with --hak that module.ifo does not list
                                       come after the listed ones
    kind "override"  priority 100 ...  override folders (by default <NWN user folder>/override when it has files)
Every copy of a file is indexed, even when several sources have a file of the same name; such clashes are listed in
`conflicts`. The priority number is the loading position, NOT the precedence. The game uses
haks (first listed wins) > module > user override > base game (nwnlib.source_rank, which every reader that needs the
winning copy uses). The base game is not indexed file by file: only its resource names go into `base_resources`, so
a reference to a base-game script can be told apart from a missing one.

SQLite schema (index.sqlite)
----------------------------
    meta(key, value)          run settings. Keys written here: module_path, module_name, indexed_at, tlk_custom_name,
                              custom_tlk, haks (JSON list of loaded hak paths in load order), haks_missing (JSON list
                              of names), nwn_root, nwn_user, tlk / tlk_base (talk table paths), base_index (number of
                              base-game names), skipped_files (JSON), tagbased_prefix_unknown (JSON: "script line N"
                              where a tag-based script prefix is set from a non-literal), dynamic_creates (JSON:
                              [script, line, blueprint ext or "*", call] for Create* calls whose blueprint name is a
                              variable or a function result), found_elsewhere (JSON: {"name.ext": [place, ...]} for
                              blueprints no loaded source holds but the toolset's temp0, the development folder or an
                              unlisted hak does - see find_missing_elsewhere). Later phases may add keys of their own.
    sources(id, path, kind, priority)    one row per folder/archive read (see above)
    files(id, source_id, relpath, resref, ext, kind, size, sha256, content_hash, status, error, node)
                              one row per file in every source. relpath: path inside the folder, or the ERF entry
                              name. resref: name without extension, lower case. kind: readable type name.
                              sha256: of the raw bytes. content_hash: a hash that ignores identity, for duplicate
                              detection (GFF: the JSON without TemplateResRef/Comment/PaletteID/ResRef; .nss: the code
                              without comments and with whitespace collapsed; .mdl: the bytes with the model's own name
                              masked, see index_mdl; NULL for other types).
                              status: 'ok' or 'error' (error holds the reason). node: the file's graph node id.
    fields(file_id, path, label, type, value)
                              every leaf field of every GFF file. path: e.g. "Creature List[3]/ScriptHeartbeat"
                              (list items as [i]); at the top level path equals label. type: GFF field type name.
                              value: text form (localised strings resolved through the talk tables, VOID data as hex).
    objects(id, file_id, node, class, is_blueprint, resref, template, tag, name, area, container, path, x, y, z)
                              one row per blueprint (is_blueprint=1, resref = template = its own name) and per placed
                              instance in an area .git, including item copies nested in inventories and stores
                              (is_blueprint=0, template = TemplateResRef, area = area resref, container = node of the
                              area or of the object holding it, path = GFF path inside the .git, x/y/z = position).
    scripts(file_id, name, has_main, has_sc, lines, norm_hash, has_ncs, source, header_comment, functions_defined,
            calls)            one row per .nss. has_main / has_sc: defines main() / StartingConditional().
                              norm_hash: same as files.content_hash. has_ncs: a .ncs of the same name was loaded from
                              any source. source: full text. header_comment: see header_comment().
                              functions_defined: comma list. calls: JSON {Name: count} of capitalised names followed
                              by "(" (engine and module functions).
    script_literals(script, line, func, literal, kind)
                              every string literal in every script, the innermost call it is an argument of, and how
                              resolve_literals classified it: script / tag / blueprint / quest / conversation / 2da /
                              var_set / var_get, a guess ending in "?" ("tag?", "script?" ...) when it only matched a
                              known name, or NULL. script is the resref, without the "script:" prefix.
    concat_literals(script, line, func, literal)
                              string pieces used to build names at run time (ExecuteScript("x_" + n)). script holds a
                              script resref, or the owner's node id / "module" for VarTable values.
    quests(tag, name, file_id, entries) / quest_entries(tag, entry_id, text, is_end)   journal (.jrl) categories
    conversations(file_id, name, entries, replies, starts, words)   size of each .dlg
    twoda(file_id, name, row, col, value, label)
                              every cell of every 2da ("****" stored as NULL). row: the line's 0-based position
                              among the data lines - the number the game uses; label: the first column as written
                              (for people only - BioWare's 2DA doc: a misnumbered row still gets its position)
    models(file_id, name, format, supermodel, textures)   what nwnlib.scan_mdl found (textures as a comma list)
    equips(owner, item, slot, full_copy)
                              items worn by a creature. owner: node id. item: item resref. slot: the GFF struct id of
                              the equipped entry, which is the equipment slot bit (nwn_analysis.SLOT_NAMES).
                              full_copy: 1 when the creature carries a full item struct, 0 when it names a blueprint.
    strrefs(file_id, path, strref, custom, has_text, status)
                              every localised string that points into a talk table. custom: 1 for the custom .tlk
                              (strref >= 0x01000000). has_text: the file also carries its own text. status: from
                              nwnlib.TlkSet.status ('ok', 'custom-missing', 'no-custom-tlk', 'base-missing'...).
    locstrings(file_id, path, strref, same, text, tlk_text)
                              localised strings with BOTH a talk-table number and text in that table's language
                              (locstring_both): same=1 when the text equals the talk-table line
    nodes(node, type, name, label, file_id, in_module)
                              the graph's nodes. in_module = 1 when the thing exists in a loaded source (module, hak or
                              override); 0 for a reference to something that was not found (may be base game).
    edges(src, dst, kind, via)   "src uses dst", with two exceptions that point the other way: tag_provider
                              (tag -> the object that carries it) and var_set (variable -> the script or object that
                              sets it). via: where the link was found - a GFF field path, "line N" of a script, or a
                              short description. The kinds are listed at CARRIER_KINDS below.
    tokens(node, token)       scratch table for name scanning; emptied by link_names()
    issues(severity, category, node, detail)   problems found while reading ('error' / 'warning' / 'info')
    conflicts(resource, sources)   "name.ext" found in several sources, e.g. "module | hak:cep2_top"
    base_resources(name)      every "resref.ext" the base game provides (empty when the install was not found)

Graph node ids
--------------
    script:<resref>        a script (.nss and/or .ncs)          bp:<resref>.<ext>    a blueprint (.uti, .utc, ...)
    area:<resref>          an area (.are/.git/.gic together)    dlg:<resref>         a conversation
    module                 module.ifo                           2da:<resref>         a 2da table
    model:<resref>         a model (.mdl)                       hak:<name>           a hak named in module.ifo
    file:<resref>.<ext>    any other GFF file (.jrl, .itp ...)  asset:<resref>.<ext> anything else (textures ...)
    inst:<area>:<path>     a placed object, path = its GFF list path in the .git, e.g. inst:town:Door List[2]
    tag:<Tag>              an object tag (case kept: tags are case-sensitive in NWScript)
    quest:<tag>            a journal category      var:<name>   a local/campaign variable      set:<name>  a tileset
Resrefs are lower-cased; tags, quest tags and variable names keep their case.

How GFF fields become edges
---------------------------
    script fields (labels On*, Script*, Mod_On*; EndConversation...)  -> event_script / module_event / dlg_script
    Conversation                                                      -> uses_conversation
    KeyName / LinkedTo (doors, placeables, triggers)                   -> key_tag / transition_tag
    InventoryRes / EquippedRes, nested ItemList / StoreList items      -> inventory
    encounter CreatureList ResRef                                      -> spawns
    instance TemplateResRef, area Tileset, model supermodel            -> template
    area .git instance lists                                           -> contains (area -> instance)
    Tag                                                                -> tag_provider (tag -> the object that has it)
    dialogue Quest / Speaker                                           -> quest_ref / speaker_tag
    module.ifo Mod_Area_list, Mod_Entry_Area, Mod_HakList              -> module_area / hak
String values that might be names (VarTable variables, conversation script parameters, script literals) are collected
first and linked in resolve_literals() once every file is known. Last, link_names() adds a conservative name_ref
edge wherever a file's content mentions another file's resref, and a companion edge from a model, texture or
material to the same-named files it needs (walkmesh, texture, .txi, .mtr; see COMPANIONS).

Checkpoint / resume
-------------------
A remote sandbox may kill any command after 180 s. With time_budget, run_index stops cleanly between two files when
the budget is spent: buffered rows are written and committed to index.sqlite and the in-memory state (graph,
pending literals, lookup tables) is written to index.state as JSON. Calling run_index again with the same arguments
resumes from the next file. A state file in any other format (an older toolkit's pickle, or a damaged file) is refused
with a message, never loaded: index.state may come with an analysis folder copied from another PC. Post-processing
(linking, validation, writing the graph) runs only when at least 20 s
are left; otherwise it runs on the next call.

Limits
------
Binary (compiled) models are only scanned for names. References to 2da rows by number are not graph edges here.
Names found by scanning text are matches, not proof of use: they make files look used (safe), never unused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

import nwnlib as n
import nwn_progress

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE sources(id INTEGER PRIMARY KEY, path TEXT, kind TEXT, priority INTEGER);
CREATE TABLE files(id INTEGER PRIMARY KEY, source_id INTEGER, relpath TEXT, resref TEXT,
    ext TEXT, kind TEXT, size INTEGER, sha256 TEXT, content_hash TEXT, status TEXT, error TEXT,
    node TEXT);
CREATE TABLE fields(file_id INTEGER, path TEXT, label TEXT, type TEXT, value TEXT);
CREATE TABLE objects(id INTEGER PRIMARY KEY, file_id INTEGER, node TEXT, class TEXT,
    is_blueprint INTEGER, resref TEXT, template TEXT, tag TEXT, name TEXT, area TEXT,
    container TEXT, path TEXT, x REAL, y REAL, z REAL);
CREATE TABLE scripts(file_id INTEGER, name TEXT, has_main INTEGER, has_sc INTEGER,
    lines INTEGER, norm_hash TEXT, has_ncs INTEGER, source TEXT, header_comment TEXT,
    functions_defined TEXT, calls TEXT);
CREATE TABLE script_literals(script TEXT, line INTEGER, func TEXT, literal TEXT, kind TEXT);
CREATE TABLE concat_literals(script TEXT, line INTEGER, func TEXT, literal TEXT);
CREATE TABLE quests(tag TEXT, name TEXT, file_id INTEGER, entries INTEGER);
CREATE TABLE quest_entries(tag TEXT, entry_id INTEGER, text TEXT, is_end INTEGER);
CREATE TABLE conversations(file_id INTEGER, name TEXT, entries INTEGER, replies INTEGER,
    starts INTEGER, words INTEGER);
CREATE TABLE twoda(file_id INTEGER, name TEXT, row TEXT, col TEXT, value TEXT, label TEXT);
CREATE TABLE models(file_id INTEGER, name TEXT, format TEXT, supermodel TEXT, textures TEXT);
CREATE TABLE equips(owner TEXT, item TEXT, slot INTEGER, full_copy INTEGER);
CREATE TABLE strrefs(file_id INTEGER, path TEXT, strref INTEGER, custom INTEGER, has_text INTEGER, status TEXT);
CREATE TABLE locstrings(file_id INTEGER, path TEXT, strref INTEGER, same INTEGER, text TEXT, tlk_text TEXT);
CREATE TABLE nodes(node TEXT PRIMARY KEY, type TEXT, name TEXT, label TEXT,
    file_id INTEGER, in_module INTEGER);
CREATE TABLE edges(src TEXT, dst TEXT, kind TEXT, via TEXT);
CREATE TABLE tokens(node TEXT, token TEXT, ov INTEGER);
CREATE TABLE issues(severity TEXT, category TEXT, node TEXT, detail TEXT);
CREATE TABLE conflicts(resource TEXT, sources TEXT);
CREATE TABLE override_edges(src TEXT, dst TEXT);
"""

INDEXES = """
CREATE INDEX ix_fields_file ON fields(file_id);
CREATE INDEX ix_fields_label ON fields(label);
CREATE INDEX ix_objects_node ON objects(node);
CREATE INDEX ix_objects_tag ON objects(tag);
CREATE INDEX ix_objects_tpl ON objects(template);
CREATE INDEX ix_edges_src ON edges(src);
CREATE INDEX ix_edges_dst ON edges(dst);
CREATE INDEX ix_lit_script ON script_literals(script);
CREATE INDEX ix_files_res ON files(resref, ext);
"""

# ---- Edge kinds -----------------------------------------------------------
# "src uses dst". CARRIER edges pass impact on transitively (if dst's behaviour
# changes, src's behaviour changes too). Other edges are references that only
# matter when the referenced thing itself is renamed/removed/re-tagged.
#   include            script #includes script               execute_script    ExecuteScript / VarTable naming a script
#   event_script       object field (OnX / ScriptX) -> script dlg_script        dialogue node action / condition script
#   uses_conversation  object's Conversation field           module_event      module.ifo Mod_OnX -> script
#   contains           area -> placed instance, holder -> item inside it
#   inventory          object carries an item blueprint      spawns            encounter / CreateObject -> blueprint
#   tag_based_script   item -> script named after its tag (EE tag-based scripting, see post_process)
#   template           instance -> its blueprint; area -> tileset; model -> supermodel; quest -> journal file
#   name_ref           the file mentions dst's resref (text scan)   companion   model/texture -> same-named helper file
#   *_tag / tag_ref    a tag named in a field or script call
#   literal_match      a string (script literal, VarTable value) equal to a known tag or blueprint name
#   quest_ref, conversation_ref, 2da_ref, module_area, hak   named by a field or a script call
# nwn_analysis imports these sets to trace impact. "tag_provider" (tag -> object) is in none of them: nwn_analysis
# handles it separately and follows it only for the object's own tag.
CARRIER_KINDS = {
    "include", "execute_script", "event_script", "dlg_script", "uses_conversation",
    "contains", "inventory", "tag_based_script", "module_event", "spawns",
}
REFERENCE_KINDS = {
    "name_ref", "companion", "template", "tag_ref", "quest_ref", "key_tag", "transition_tag", "speaker_tag",
    "conversation_ref", "module_area", "hak", "2da_ref", "literal_match",
}
SOFT_KINDS = {"var_read", "var_set"}  # coupling through local/campaign variables

# ---- GFF label knowledge ---------------------------------------------------
# The instance lists of an area's .git file: list label -> (object class, blueprint extension). The labels (with
# their spaces and the bare "List" for items) are as in BioWare's GIT format documentation.
GIT_LIST_CLASS = {
    "Creature List": ("creature", "utc"), "Door List": ("door", "utd"),
    "Placeable List": ("placeable", "utp"), "List": ("item", "uti"),
    "StoreList": ("store", "utm"), "SoundList": ("sound", "uts"),
    "TriggerList": ("trigger", "utt"), "WaypointList": ("waypoint", "utw"),
    "Encounter List": ("encounter", "ute"),
}
EXT_CLASS = {"uti": "item", "utc": "creature", "utp": "placeable", "utd": "door",
             "ute": "encounter", "utm": "store", "uts": "sound", "utt": "trigger",
             "utw": "waypoint"}
BLUEPRINT_EXTS = set(EXT_CLASS)
# A ResRef field whose label starts with On / Script / Mod_On holds an event script: "OnHeartbeat" (areas, doors,
# placeables), "ScriptHeartbeat" (creatures), "Mod_OnModLoad" (module.ifo).
SCRIPT_LABEL_RE = re.compile(r"^(On|Script|Mod_On)", re.I)
# Script fields inside a .dlg: node action (Script), link condition (Active), and the two end-of-conversation scripts.
DLG_SCRIPT_LABELS = {"Script", "Active", "EndConversation", "EndConverAbort"}

# ---- NWScript function knowledge ------------------------------------------
# Engine function -> what its string argument names. A string literal passed to one of these becomes a typed edge
# in resolve_literals ("script" -> execute_script, "tag" -> tag_ref, "blueprint" -> spawns, ...).
FUNC_KIND = {}
for f in ("ExecuteScript", "SetEventScript", "AddScriptToEvent"):
    FUNC_KIND[f] = "script"
for f in ("GetObjectByTag", "GetNearestObjectByTag", "GetItemPossessedBy", "GetWaypointByTag",
          "GetFirstObjectByTag", "GetNearestObjectByTagAndType"):
    FUNC_KIND[f] = "tag"
for f in ("CreateObject", "CreateItemOnObject", "CreateItemOnObjectVoid", "CreateObjectVoid"):
    FUNC_KIND[f] = "blueprint"
for f in ("AddJournalQuestEntry", "RemoveJournalQuestEntry", "GetJournalQuestExperience"):
    FUNC_KIND[f] = "quest"
for f in ("ActionStartConversation", "BeginConversation", "StartConversation"):
    FUNC_KIND[f] = "conversation"
for f in ("Get2DAString",):
    FUNC_KIND[f] = "2da"
# Variable writers / readers by name pattern: SetLocalInt, SetCampaignString, DeleteLocalObject ... / GetLocalInt ...
# The literal passed to them is the variable name (a var: node).
VAR_SET_RE = re.compile(r"^(SetLocal|SetCampaign|DeleteLocal|DeleteCampaign)\w*$")
VAR_GET_RE = re.compile(r"^(GetLocal|GetCampaign)\w*$")
# The argument position (0-based) that holds the name for calls with more than one string argument (nwscript.nss):
# CreateObject(type, BLUEPRINT, location, appear, new tag), CreateItemOnObject(BLUEPRINT, target, stack, new tag),
# Get2DAString(2DA, column, row), SetLocalString(object, NAME, value), SetCampaignString(campaign, NAME, value, pc).
# lex_nss labels a string in any other position "<call>:arg<n>", so it is never read as that name.
NAME_ARG = {"CreateObject": 1, "CreateObjectVoid": 1, "CreateItemOnObject": 0, "CreateItemOnObjectVoid": 0,
            "Get2DAString": 0, "ActionStartConversation": 1, "BeginConversation": 0}
for _f in ("SetLocalInt", "SetLocalFloat", "SetLocalString", "SetLocalObject", "SetLocalLocation", "SetLocalJson",
           "GetLocalInt", "GetLocalFloat", "GetLocalString", "GetLocalObject", "GetLocalLocation", "GetLocalJson",
           "DeleteLocalInt", "DeleteLocalFloat", "DeleteLocalString", "DeleteLocalObject", "DeleteLocalLocation",
           "DeleteLocalJson", "SetCampaignInt", "SetCampaignFloat", "SetCampaignString", "SetCampaignVector",
           "SetCampaignLocation", "SetCampaignJson", "GetCampaignInt", "GetCampaignFloat", "GetCampaignString",
           "GetCampaignVector", "GetCampaignLocation", "GetCampaignJson", "DeleteCampaignVariable"):
    NAME_ARG[_f] = 1

# Files whose own content may mention other files by name (scanned for resref tokens).
SCAN_EXTS = n.GFF_EXTENSIONS | {"2da", "mdl", "set", "txi", "nss", "ncs", "ssf", "mtr", "shd",
                                "txt", "ini", "ltr", "wok", "pwk", "dwk"}
# Whole-archive files an override folder may hold by accident (a server backup copied in): skipped there. The game
# loads only loose resources from override; reading a .hak here would make it look loaded (a reviewer, 2026-10-30).
CONTAINER_EXTS = {"mod", "hak", "erf", "bif", "key", "nwm", "sav"}
# Where an edge was found matters to the build audit: the clean module is re-indexed without override folders, so where
# the module (or a hak) has its own copy of a file an override folder also holds, the audit judges the original by the
# module copy's references alone (nwn_audit._reach_as_clean). The index records, per (src, dst) pair, whether EVERY
# reference between them came from override copies (table override_edges). Attribution follows each reference to the
# copy it was read from: edges made while reading a source take that source's kind; a literal or tag queued while
# reading keeps its copy's kind for post_process (two adversarial tests, 2026-10-30: a text marker in `via` set
# while reading was wrong for literals resolved later, tag-based edges and resumed runs, and broke readers of `via`).
# Companion files: if the first is kept, the second must be kept too.
COMPANIONS = {"mdl": ("wok", "pwk", "dwk", "tga", "dds", "plt", "txi", "mtr"), "tga": ("txi", "mtr"), "dds": ("txi", "mtr"),
              "plt": ("txi",), "mtr": ("tga", "dds", "txi")}   # a model's own-name texture/material is used by it
TOKEN_RE = re.compile(rb"[A-Za-z0-9_-]{3,32}")   # "-" occurs in real resrefs (tcge0_msc-fence)

# Name prefixes of BioWare / common-package scripts. Used only when the base game's KEY index could not be read
# (is_base_script): a missing script with one of these prefixes is treated as base game, not reported as missing.
# ExecuteScript(GetResRef(<object>) ...): the script named after an object's resref is run (resref-based item scripts)
RESREF_EXEC_RE = re.compile(r"\bExecuteScript\s*\(\s*GetResRef\s*\(", re.I)

BASE_GAME_PREFIXES = ("nw_", "x0_", "x1_", "x2_", "x3_", "nw_c2_", "nw_ch_", "nw_g0_",
                      "nw_o2_", "nw_s0_", "nw_s1_", "nw_s2_", "nw_s3_", "gen_", "k_", "cnr_", "plc_")


def sha256(b: bytes) -> str:
    """Hex SHA-256 of b (used for files.sha256 and the content hashes)."""
    return hashlib.sha256(b).hexdigest()


# ---------------------------------------------------------------------------
# NWScript lexer: strip comments, find literals with their enclosing call
# ---------------------------------------------------------------------------
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


# a "..." string literal in comment-free NWScript (lex_nss output): escapes \" and \\ included, never across a line
STRING_LIT_RE = re.compile(r'"(?:[^"\\\n]|\\.)*"')


def _plain(t):
    """Text as the player reads it, for comparing an embedded string with a talk-table line: line ends unified and
    white space at the ends ignored (the toolset and tlk editors differ on both)."""
    return t.replace("\r\n", "\n").replace("\r", "\n").strip()


def locstring_both(value, tlk):
    """(same, text, tlk_text) for a localised string that holds BOTH a talk-table number and its own text in the
    talk table's language, when that matters to players; else None.

    Why it matters (nwn-issues #370, a tester's report): the game shows the embedded text to players whose language
    has one, and the talk-table line to everyone else - so a name edited in an English toolset reaches English
    players only, while others see the original (or the other way round). same=1: the embedded text equals the
    talk-table line, so it adds nothing - remove it and every language gets its own translation. same=0: the text was
    changed on purpose - set the number to -1 (none) so every player sees that text.

    Judged only on what can be judged: the talk-table line must exist (a missing one is broken_strref's business) and
    the string must have a male/neutral text (key language*2) in the table's language. A female text (language*2+1)
    that differs from the male one is a deliberate gendered text (the game's female lines live in dialogF.tlk, not
    read here): not judged. A CUSTOM talk-table number whose text equals its line is not reported (None): the custom
    .tlk has one language, so every player already sees the same words, and the embedded text is what shows when a
    player's game can't load the custom .tlk - removing it would only lose that fallback (an independent review).
    value: an nwnlib.LocString. tlk: the nwnlib.TlkSet in use. Never raises."""
    try:
        if value.strref == n.BAD_STRREF or tlk.status(value.strref) != "ok":
            return None
        custom = value.strref >= n.CUSTOM_TLK_BIT
        table = tlk.custom if custom else tlk.base
        lang = getattr(table, "language", 0) or 0
        if lang < 0 or lang > 0x7FFFFFFF:
            return None
        male, female = value.entries.get(lang * 2) or "", value.entries.get(lang * 2 + 1) or ""
        if not male or (female and _plain(female) != _plain(male)):
            return None
        line = tlk.get(value.strref)
        same = _plain(male) == _plain(line)
        if same and custom:
            return None
        return int(same), male[:200], line[:200]
    except Exception:  # noqa - an odd value is simply not judged
        return None


# one #include directive: the word, optional space or /* comments */, then the quoted name
INCLUDE_ON_LINE = re.compile(r'#\s*include\s*(?:/\*.*?\*/\s*)*"([^"]+)"')
# a line counts as code of its own (what makes the compiler skip a file it has already started) only when it holds
# an identifier, number or keyword: the compiler drops characters it doesn't know ($, @, \, a UTF-8 byte-order
# mark) without making anything of them (a second adversarial pass, against scriptcomplexical.cpp)
CODE_CHAR = re.compile(r"[A-Za-z0-9_]")


def lex_nss(src: str):
    """Returns (code_without_comments, includes, literals[(line, func, literal, concatenated)]).

    A small hand-written scanner, not a full parser. src: the script text. code_without_comments keeps every
    newline, so line numbers in it match the original file. includes: [(line, name lower case)].
    literals: each "..." string with its line, the innermost function call it appears in (or None), and whether it
    is glued to something with "+" (then it is only a piece of a name). Never raises."""
    out = []
    includes = []
    literals = []
    # one entry per open "(": [function name before it (None for a plain bracket), argument index so far]
    stack: List[list] = []
    i, line, L = 0, 1, len(src)
    last_ident = None   # identifier just before a "(" names the call that is being opened
    last_sig = ""  # last non-blank character emitted (for detecting "..." + / + "...")
    # stack: one entry per open "(" - the function name before it, or None for a plain bracket
    while i < L:
        c = src[i]
        if c == "\n":
            line += 1; out.append(c); i += 1; continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = L if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)       # an unclosed block comment runs to the end of the file
            seg = src[i:(L if j < 0 else j + 2)]
            # the comment is dropped but its newlines are kept so later line numbers stay right
            line += seg.count("\n"); out.append("\n" * seg.count("\n"))
            i = L if j < 0 else j + 2
            continue
        if c == "#":
            j = src.find("\n", i)
            directive = src[i:(L if j < 0 else j)]
            # #include "x0_i0_spells" -> x0_i0_spells. The compiler reads #include and the string as two tokens, so
            # #include"b" (no space), a /* comment */ between them and a second #include on the same line all count
            # (a second adversarial pass: such includes were missed, and a loop through them was never reported)
            m = None
            for m_ in re.finditer(INCLUDE_ON_LINE, directive):
                if m_.start() != (m.end() if m else 0) and directive[(m.end() if m else 0):m_.start()].strip():
                    break                           # something other than space before it: not a directive
                includes.append((line, m_.group(1).lower()))
                m = m_
            if m is None and re.fullmatch(r"#\s*include\s*(?:/\*.*?\*/\s*)*(?://.*|/\*.*)?", directive):
                # #include with its name on a later line: the compiler takes the next token, the string
                nxt = re.match(r'\s*"([^"\n]+)"', src[(L if j < 0 else j):])
                if nxt:
                    includes.append((line, nxt.group(1).lower()))
            # a comment after the directive is a comment (#include "x" // no main() here), not code: the directive
            # ends where it starts, and the normal scan takes it from there (also a /* that runs on to later lines)
            # (outside "..." only: #define X "//" keeps its text)
            cut, k, quoted = len(directive), m.end() if m else 1, False
            while k < len(directive):
                ch2 = directive[k]
                if ch2 == '"':
                    quoted = not quoted
                elif not quoted and directive.startswith(("//", "/*"), k):
                    cut = k
                    break
                k += 1
            out.append(directive[:cut])
            i += cut
            continue
        if c == '"':
            # a string ends at the closing quote or, if unclosed, at the end of the line; escapes (\" \n) are kept
            # as written so they don't end the string early
            j = i + 1
            buf = []
            while j < L and src[j] != '"' and src[j] != "\n":
                if src[j] == "\\" and j + 1 < L:
                    buf.append(src[j:j + 2]); j += 2; continue
                buf.append(src[j]); j += 1
            lit = "".join(buf)
            # Only the innermost call counts, e.g. SetLocalInt(o, "X", ...). For calls whose name argument sits at a
            # known position (NAME_ARG), a string in another position is not that name and is labelled
            # "<call>:arg<n>": CreateObject(.., "plc_invisobj", .., FALSE, "NEW_TAG") - the 5th is the new object's
            # tag, not a blueprint; SetLocalString(o, "VAR", "value") - the 3rd is a value, not a variable name.
            func = stack[-1][0] if stack else None
            if func in NAME_ARG and stack[-1][1] != NAME_ARG[func]:
                func = f"{func}:arg{stack[-1][1] + 1}"
            prev = last_sig
            k = j + 1
            while k < L and src[k] in " \t":
                k += 1
            # "+" just before the literal, or just after it on the same line: it is glued into a longer name
            concat = prev == "+" or (k < L and src[k] == "+")
            literals.append((line, func, lit, concat))
            out.append('"' + lit + '"')
            i = j + 1
            last_ident = None
            last_sig = '"'
            continue
        m = _IDENT.match(src, i)
        if m:
            last_ident = m.group(0)
            out.append(last_ident)
            i = m.end()
            last_sig = last_ident[-1]
            continue
        if c == "(":
            stack.append([last_ident, 0])
        elif c == "," and stack:
            stack[-1][1] += 1           # commas inside a nested call belong to that call's own entry
        elif c == ")":
            if stack:
                stack.pop()
        if not c.isspace():
            last_ident = None
            last_sig = c
        out.append(c)
        i += 1
    return "".join(out), includes, literals


# Header-comment lines that say nothing about what the script does: generator banners (Lilac Soul, Script Wizard),
# vault links, author/date/copyright lines, empty "Name:" lines and blank lines.
BOILERPLATE_RE = re.compile(r"lilac soul|script generator|nwvault|neverwintervault|script wizard|"
                            r"^created by\b|^created on\b|^copyright|^\(c\)|^file:\s|^name:\s*$|^\s*$", re.I)
# "Put this script OnEnter" / "Put this on the Action Taken event" -> the event name (group 1), kept as a hint
# of where the script is meant to be attached.
PLACEMENT_RE = re.compile(r"put this (?:script )?(?:in the |on the |under the |in |on )?"
                          r"(on\w+|[\w ]*?(?:action taken|text appears when|event|handle|slot)\b[\w ]*)", re.I)


def header_comment(src: str) -> str:
    """Leading comment of a script (authors describe it there). Skips Lilac Soul / BioWare
    generator banners and keeps a 'Put this script OnX' placement hint.

    src: script text. Returns one line of at most 600 characters, starting with "[Place: <event>] " when a
    placement hint was found; "" when the script has no leading comment."""
    s = src.lstrip("\ufeff \t\r\n")
    out = []
    lines = s.splitlines()
    i = 0
    while i < len(lines):
        t = lines[i].strip()
        if t.startswith("/*"):
            j = i
            block = []
            while j < len(lines):
                block.append(lines[j])
                if "*/" in lines[j]:
                    break
                j += 1
            body = "\n".join(block)
            body = body[2:body.find("*/")] if "*/" in body else body[2:]
            out += [l.strip(" *\t/") for l in body.splitlines()]
            i = j + 1
        elif t.startswith("//"):
            out.append(t.lstrip("/: ").strip(" *\t:"))
            i += 1
        elif t == "" and out:
            i += 1
        else:
            break
    hint = None
    kept = []
    for l in out:
        m = PLACEMENT_RE.search(l)
        if m and not hint:
            hint = m.group(1).strip()
        if not l or set(l) <= set("-=*:_#/") or BOILERPLATE_RE.search(l) or re.match(r"^(script generated by|for download|v\.?\s*\d)", l, re.I):
            continue
        if hint and l.lower().startswith("put this"):
            continue
        kept.append(l)
    txt = " ".join(kept)
    if hint:
        txt = f"[Place: {hint}] " + txt
    return txt[:600]


def normalise_code(code: str) -> str:
    """Collapse all whitespace to single spaces, so two scripts that differ only in layout hash the same."""
    return re.sub(r"\s+", " ", code).strip()


# OBJECT_TYPE_<X> constant of CreateObject -> the blueprint extension it creates from
OBJECT_TYPE_EXT = {"CREATURE": "utc", "ITEM": "uti", "PLACEABLE": "utp", "STORE": "utm", "WAYPOINT": "utw",
                   "DOOR": "utd", "TRIGGER": "utt", "ENCOUNTER": "ute"}


def call_args(code, pos):
    """The top-level arguments of the call whose "(" ends just before `pos` in comment-free code, stripped:
    'CreateObject(OBJECT_TYPE_ITEM, GetName(o), l)' -> ['OBJECT_TYPE_ITEM', 'GetName(o)', 'l']. Commas and brackets
    inside nested calls or "strings" don't split. Stops at the matching ")" (or the end of the code)."""
    args, depth, cur, i, in_str = [], 0, [], pos, False
    while i < len(code):
        c = code[i]
        if in_str:
            in_str = c != '"' or code[i - 1] == "\\"
        elif c == '"':
            in_str = True
        elif c in "([":
            depth += 1
        elif c in ")]":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            args.append("".join(cur).strip()); cur = []; i += 1
            continue
        cur.append(c)
        i += 1
    last = "".join(cur).strip()
    return args + [last] if last or args else args


# ---------------------------------------------------------------------------
class Checkpoint(Exception):
    """Raised inside add_source when the time budget is spent; carries (source_id, next_item_index)."""
    def __init__(self, sid, j):
        super().__init__(f"checkpoint at source {sid} item {j}")
        self.sid, self.j = sid, j


# module.ifo fields that name haks and the custom talk table. They become hak edges (and meta), never name tokens:
# a hak is often named like a file inside it (cep2_core0.hak holds cep2_core0.txt), and a rebuild renames the hak,
# so treating the name as a mention would make that file look used in the original and lost in the clean build.
IFO_NOT_NAMES = frozenset({"Mod_Hak", "Mod_CustomTlk"})


class Indexer:
    """Reads sources one by one into index.sqlite and builds the dependency graph in memory.

    Normal use (as run_index does): add_source() for the module, then each hak and override folder, then
    post_process() once, which links names, validates and writes the graph tables. Rows that are numerous (fields,
    strrefs, tokens) are buffered and written in batches; the graph (nodes, edges) and issues stay in memory until
    post_process. Reads sources only; writes only inside out_dir."""

    def __init__(self, out_dir, tlk_path=None, write_json=True, verbose=True, resume=False):
        """out_dir: analysis folder (created if needed). tlk_path: a nwnlib.TlkSet, or a path to a custom .tlk, or
        None. write_json: also write json/ (conversations/ is always written). resume: open the existing
        index.sqlite of an interrupted run instead of deleting it and creating a new schema."""
        self.out_dir = out_dir
        self.write_json = write_json
        self.verbose = verbose
        os.makedirs(out_dir, exist_ok=True)
        db_path = os.path.join(out_dir, "index.sqlite")
        if os.path.exists(db_path) and not resume:
            os.remove(db_path)
        self.db = sqlite3.connect(db_path)
        if not resume:
            self.db.executescript(SCHEMA)
        self.budget = None            # (deadline, state_path) when running in time-boxed chunks
        self.tlk = tlk_path if isinstance(tlk_path, n.TlkSet) else n.TlkSet(custom=n.Tlk(tlk_path) if tlk_path else None)
        self.strref_rows = []
        self.locstr_rows = []       # localised strings holding both a talk-table number and text (locstring_both)
        self.nodes: Dict[str, dict] = {}
        self.edges: List[Tuple[str, str, str, str]] = []
        self.field_rows = []
        self.issue_rows = []
        self.base_names = set()    # "resref.ext" names the base game provides (empty: install not found/not set)
        self.skipped = []          # non-game files in the module folder (not indexed, not packed)
        self.resources = defaultdict(list)   # "resref.ext" -> [(source_id, file_id)]
        self.tags = defaultdict(set)          # tag -> {node}
        # (owner node, line, func, literal): strings that may name something, resolved after all files are read.
        # Owner is a script, or an object/module for VarTable values and dialogue parameters (line 0).
        self.pending_literals = []
        self.file_nodes = {}                  # "resref.ext" -> node
        self.token_rows = []                  # (node, token) buffered for the tokens table (name scanning)
        self.concat_literals = []            # string pieces used to build names at runtime
        self.concat_keys = set()
        self.str_consts = []                 # (script, line, name, value) string constants/variables with a literal value
        self.glued_idents = set()            # identifiers used to build a name at runtime (x + y, x += y, y = x ...)
        self.obj_types = {}                  # (script node, line, name) -> blueprint ext from CreateObject(OBJECT_TYPE_..)
        self.wrappers = {}                   # module function -> kind, when it passes a string parameter on to
                                             # CreateObject / CreateItemOnObject / ExecuteScript / ActionStartConversation
        self.tagbased_prefixes = set()
        self.prefix_mod = set()              # tag-based prefixes a copy that is NOT an override's set
        self.tagbased_unknown = []           # "script line N" where a tag-based prefix is set from a non-literal
        self.dynamic_creates = []            # (script, line, blueprint ext or "*", call) - see index_nss
        self._cur_tokens = None
        self.stats = defaultdict(int)
        # json/ and conversations/ hold one copy per file name: the one the game uses. written_copies remembers
        # the rank (see add_source) of the copy written so far, so a later, losing copy doesn't overwrite it.
        self.written_copies = {}
        self._cur_rank = 1000
        self._cur_kind = ""                  # kind of the source being read (edge() attributes edges to it)
        self.edge_ov = {}                    # "src\tdst" -> 1 while every edge between them came from an override copy
        self.tag_mod = set()                 # "tag\tnode" carried by a copy that is NOT an override's

    def log(self, *a):
        """Print a progress line when verbose."""
        if self.verbose:
            print(*a, flush=True)

    # ---- graph helpers ----
    def node(self, nid, ntype, name, label=None, file_id=None, in_module=0):
        """Create graph node nid, or update it, and return nid.

        A node is often created first as a bare reference (in_module=0, no file) and later by the file itself, so
        an update only adds information: in_module is raised to 1, a missing file_id is filled, and a label is
        replaced only while it is still the plain name. The type of an existing node never changes."""
        cur = self.nodes.get(nid)
        if cur is None:
            self.nodes[nid] = dict(type=ntype, name=name, label=label or name,
                                   file_id=file_id, in_module=in_module)
        else:
            if in_module:
                cur["in_module"] = 1
            if file_id and not cur["file_id"]:
                cur["file_id"] = file_id
            if label and cur["label"] == cur["name"]:
                cur["label"] = label
        return nid

    def edge(self, src, dst, kind, via="", ov=None):
        """Record the edge src -> dst of the given kind (see CARRIER_KINDS); via says where it was found. ov: True when
        the reference was read from an override folder's copy (None = the source being read decides); the pair is
        listed in override_edges only while every edge between the two came from such copies."""
        if ov is None:
            ov = self._cur_kind == "override"
        key = src + "\t" + dst
        self.edge_ov[key] = min(self.edge_ov.get(key, 1), int(ov))
        # edges repeat the same node ids and kinds many times: interning keeps one copy of each string in memory
        self.edges.append((sys.intern(src), sys.intern(dst), sys.intern(kind), sys.intern(via)))

    def issue(self, severity, category, node, detail):
        """Record a finding ('error' / 'warning' / 'info') for the issues table."""
        self.issue_rows.append((severity, category, node, detail))

    def text(self, v) -> str:
        """Readable text of a GFF value: a localised string through the talk tables, None as ""."""
        if isinstance(v, n.LocString):
            return v.text(self.tlk)
        return "" if v is None else str(v)

    def file_node(self, resref, ext, fid):
        """Canonical graph node for a file (see "Graph node ids" in the module docstring); creates it as in_module.

        Several files can share one node: .nss and .ncs -> script:x, and .are/.git/.gic -> area:x."""
        if ext in ("nss", "ncs"):
            nid = f"script:{resref}"; t = "script"; name = resref
        elif ext in BLUEPRINT_EXTS:
            nid = f"bp:{resref}.{ext}"; t = "blueprint"; name = f"{resref}.{ext}"
        elif ext in ("are", "git", "gic"):
            nid = f"area:{resref}"; t = "area"; name = resref
        elif ext == "dlg":
            nid = f"dlg:{resref}"; t = "conversation"; name = resref
        elif ext == "ifo":
            nid = "module"; t = "module"; name = "module"
        elif ext == "2da":
            nid = f"2da:{resref}"; t = "2da"; name = resref
        elif ext == "mdl":
            nid = f"model:{resref}"; t = "model"; name = resref
        elif ext == "hak":
            nid = f"hak:{resref}"; t = "hak"; name = resref
        elif ext in n.GFF_EXTENSIONS:
            nid = f"file:{resref}.{ext}"; t = "file"; name = f"{resref}.{ext}"
        else:
            nid = f"asset:{resref}.{ext}"; t = "asset"; name = f"{resref}.{ext}"
        self.node(nid, t, name, file_id=fid, in_module=1)
        return nid

    # ---- source loading ----
    def add_source(self, path, kind, priority, start=0, sid=None):
        """Index every file of one source (a folder or an ERF archive such as .mod / .hak). Returns its source id.

        kind: "module", "hak" or "override"; priority: see "Sources and priority" in the module docstring.
        start / sid: resume an interrupted source at item number start, reusing its existing sources row.
        Raises Checkpoint when the time budget runs out (rows read so far are committed first). Files that fail
        to read or parse are recorded (files.status='error' and an issue) rather than stopping the run.
        Only reads the source."""
        if not os.path.exists(path):
            # gone between two checkpointed runs (a hak or an override copy moved away): recorded, not a crash. The
            # files it held so far stay in the index, as "resuming" would have left them
            self.issue("warning", "source_missing", "module", f"{kind} {path} was not found when the analysis resumed; "
                       "what it holds is missing from this analysis - put it back and Analyse again")
            self.log(f"  {kind}: {path}  (not found - skipped)")
            self._cur_kind = ""
            return sid if sid is not None else self.db.execute(
                "INSERT INTO sources(path, kind, priority) VALUES (?,?,?)", (os.path.abspath(path), kind, priority)).lastrowid
        if sid is None:
            cur = self.db.execute("INSERT INTO sources(path, kind, priority) VALUES (?,?,?)",
                                  (os.path.abspath(path), kind, priority))
            sid = cur.lastrowid
        # precedence of this source's copies (lower wins), the game's order (nwnlib.source_rank)
        self._cur_rank = n.source_rank(kind, priority)
        self._cur_kind = kind
        # (relpath, resref, ext, loader). The loader reads the bytes only when the file's turn comes, so a big hak
        # is never held in memory whole. "Resume at item j" relies on the next run listing the items in the same
        # order (ERF entry order; os.walk order of an unchanged folder - it is not sorted here).
        items = []
        if os.path.isdir(path):
            links = []
            for full, rel in n.walk_folder(path, links):
                fn = os.path.basename(full)
                base, dot, ext = fn.rpartition(".")
                if fn.startswith(".") or not dot or ext.lower() not in n.EXT_TO_RESTYPE:
                    if kind == "module":
                        self.skipped.append(rel)
                    continue
                if kind == "override" and ext.lower() in CONTAINER_EXTS:
                    continue    # the game never loads a .mod/.hak/.bif left in an override folder; neither do we
                items.append((rel, base.lower(), ext.lower(), (lambda r=rel: n.read_file_inside(path, r))))
            if links and start == 0:
                # recorded once: a resumed source lists the same links again
                hak_node = f"hak:{os.path.splitext(os.path.basename(os.path.normpath(path)))[0].lower()}"
                self.issue("warning", "symlink_skipped", hak_node if kind == "hak" else "module",
                           f"{len(links)} symbolic link(s) in {path} were not read: a link can point outside the folder, "
                           "and its target would be indexed and packed into the build as part of the module ("
                           + ", ".join(links[:6]) + (" …" if len(links) > 6 else "") + "). Copy the real files in "
                           "if they belong to the module")
        else:
            erf = n.Erf(path)
            # nwnlib.Erf has already renamed entries with unsafe names (path characters or reserved device names, see
            # nwnlib.safe_resref) to invalid_name_<n>, so they can't steer the json/ file names; report each one
            for bad in erf.bad_names:
                self.issue("error", "unsafe_name", f"file:{bad}", f"{os.path.basename(path)} contains an entry with an "
                           f"unsafe name {bad!r} (path characters or reserved device name); it was renamed and ignored")
            for e in erf.entries:
                items.append((e.filename, e.resref, e.ext, (lambda e=e, erf=erf: erf.read(e))))
        self.log(f"  {kind}: {path}  ({len(items)} files{f', resuming at {start}' if start else ''})")
        erf = None if os.path.isdir(path) else erf
        try:
            for j, (relpath, resref, ext, loader) in enumerate(items):
                if j < start:
                    continue           # already indexed by an earlier, checkpointed run
                if self.budget and time.time() > self.budget[0]:
                    raise Checkpoint(sid, j)     # stop between two files, never half-way through one
                size = self.load_file(sid, relpath, resref, ext, loader)
                if nwn_progress.ENABLED:
                    self.tick(ext, size, os.path.basename(os.path.normpath(path)))
        finally:
            # also on Checkpoint: close the archive and commit, so the rows match what save_state records
            if erf is not None:
                erf.close()
            self.db.commit()
        if nwn_progress.ENABLED:
            self.tick(None, 0, os.path.basename(os.path.normpath(path)), force=True)
        return sid

    def tick(self, ext, size, source, force=False):
        """Progress for the dashboard: cost units done so far (throttled to ~3 lines a second)."""
        if ext is not None:
            self._done_units = getattr(self, "_done_units", 0.0) + nwn_progress.cost(ext, size)
            self._done_files = getattr(self, "_done_files", 0) + 1
        now = time.time()
        if force or now - getattr(self, "_last_tick", 0) >= 0.33:
            self._last_tick = now
            nwn_progress.emit(phase="index", done_units=round(getattr(self, "_done_units", 0.0), 1),
                              done_files=getattr(self, "_done_files", 0), source=source)

    # ---- checkpoint / resume (time-boxed runs: the device sandbox kills long jobs) ----
    # Everything held in memory between files. save_state writes these to index.state as JSON; load_state puts them
    # back. Anything already in index.sqlite (files, fields flushed so far, objects, scripts ...) is not repeated here.
    STATE_ATTRS = ("strref_rows", "nodes", "edges", "field_rows", "issue_rows", "base_names", "skipped",
                   "resources", "tags", "pending_literals", "file_nodes", "concat_literals",
                   "concat_keys", "tagbased_prefixes", "stats", "tlk_info", "str_consts", "glued_idents", "wrappers", "obj_types",
                   "written_copies", "tagbased_unknown", "dynamic_creates", "edge_ov", "tag_mod", "prefix_mod")
    # JSON has no sets and no tuple dictionary keys: these are written as sorted lists (obj_types as [key, value]
    # pairs) and rebuilt by load_state. Tuples come back as lists, which every reader of these attributes accepts.
    STATE_SETS = ("base_names", "concat_keys", "tagbased_prefixes", "glued_idents", "tag_mod", "prefix_mod")
    STATE_FORMAT = "nwn_index checkpoint 5"      # 1 was a pickle (it could run code from the file; never read now);
    #                                               2 had no ov column in tokens, 3 four-part pending literals (1.5.7),
    #                                               4 no locstrings table (1.5.8)

    def save_state(self, state_path, progress):
        """Write a checkpoint: flush buffered rows, commit, and write the in-memory state to state_path as JSON.

        progress: dict(sources=plan, pos=(source index, item index), phase="sources" | "post") - where to resume.
        The file is written to a .tmp name and then renamed, so a kill during the write leaves the previous
        checkpoint intact (os.replace is atomic on the same disk)."""
        self.flush_fields()
        self.db.commit()
        st = {"format": self.STATE_FORMAT}
        for k in self.STATE_ATTRS:
            v = getattr(self, k, None)
            if k in self.STATE_SETS:
                v = sorted(v)
            elif k == "tags":
                v = {t: sorted(nodes) for t, nodes in v.items()}
            elif k == "obj_types":
                v = [[list(key), ext] for key, ext in v.items()]
            st[k] = v
        st["progress"] = progress
        # the highest files / sources ids this state knows about: rows above them (committed by a later step that
        # was killed before its state file was written) are removed by load_state, so they are never indexed twice
        st["max_file_id"] = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM files").fetchone()[0]
        st["max_source_id"] = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM sources").fetchone()[0]
        with open(state_path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(st, fh)
        os.replace(state_path + ".tmp", state_path)

    def load_state(self, state_path):
        """Restore the in-memory state written by save_state and return its progress dict.

        Raises ValueError when the file is not a checkpoint in this version's JSON format (damaged, or the pickle an
        older toolkit wrote): such a file is never resumed from. Only data is read; nothing in it is run."""
        try:
            with open(state_path, encoding="utf-8") as fh:
                st = json.load(fh)
        except (ValueError, UnicodeDecodeError):
            st = None
        if not isinstance(st, dict) or st.get("format") != self.STATE_FORMAT:
            raise ValueError(f"{state_path} is not a checkpoint this toolkit can resume (damaged, or written by an "
                             "older version) - delete index.state and run the analysis again to start the index afresh")
        for k in self.STATE_ATTRS:
            if k in st:
                setattr(self, k, st[k])
        for k in self.STATE_SETS:
            setattr(self, k, {tuple(x) if isinstance(x, list) else x for x in getattr(self, k)})
        self.obj_types = {tuple(key): ext for key, ext in self.obj_types}
        self.resources = defaultdict(list, self.resources)
        self.tags = defaultdict(set, {t: set(nodes) for t, nodes in self.tags.items()})
        self.stats = defaultdict(int, self.stats)
        self._drop_rows_after(st["max_file_id"], st["max_source_id"])
        return st["progress"]

    def _drop_rows_after(self, max_file_id, max_source_id):
        """Remove rows the state file doesn't know about: a run killed between committing a step's rows and writing
        its state leaves rows for files this state will index again. Those files (and everything keyed by them)
        go; tokens stay (link_names reads them DISTINCT, so a repeat is harmless)."""
        fids = [r[0] for r in self.db.execute("SELECT id FROM files WHERE id > ?", (max_file_id,))]
        if fids:
            nodes = [r[0] for r in self.db.execute("SELECT DISTINCT node FROM files WHERE id > ? AND node IS NOT NULL "
                                                   "AND node NOT IN (SELECT node FROM files WHERE id <= ? AND node IS NOT NULL)",
                                                   (max_file_id, max_file_id))]
            self.log(f"  resume: dropping {len(fids)} file row(s) left by an interrupted step")
            for tbl in ("fields", "strrefs", "locstrings", "objects", "scripts", "conversations", "twoda", "models"):
                self.db.execute(f"DELETE FROM {tbl} WHERE file_id > ?", (max_file_id,))
            # quest entries are keyed by tag and equips by the owner's node: only keys no surviving file shares are
            # cleared (a shared key would lose the surviving file's rows)
            self.db.execute("DELETE FROM quest_entries WHERE tag IN (SELECT tag FROM quests WHERE file_id > ?) "
                            "AND tag NOT IN (SELECT tag FROM quests WHERE file_id <= ?)", (max_file_id, max_file_id))
            self.db.execute("DELETE FROM quests WHERE file_id > ?", (max_file_id,))
            self.db.executemany("DELETE FROM equips WHERE owner=?", ((nd,) for nd in nodes))
            self.db.execute("DELETE FROM files WHERE id > ?", (max_file_id,))
        self.db.execute("DELETE FROM sources WHERE id > ?", (max_source_id,))
        self.db.commit()

    def wins(self, key):
        """Should the copy of `key` ("resref.ext") from the source being read be written to json/ or conversations/?
        True unless a copy from a source the game prefers (lower rank) was written already; records this copy."""
        prev = self.written_copies.get(key)
        if prev is not None and prev < self._cur_rank:
            return False
        self.written_copies[key] = self._cur_rank
        return True

    def load_file(self, sid, relpath, resref, ext, loader):
        """Index one file: add its files row and graph node, then parse it by type. Returns its size in bytes.

        loader: function returning the file's bytes. A file that can't be read gets a files row with
        status='error' (no node); a file that can't be parsed keeps its row and node, gets status='error' and a
        parse_error issue, and is still scanned for names. Never raises for bad content."""
        try:
            data = loader()
        except Exception as ex:  # noqa
            self.db.execute("INSERT INTO files(source_id, relpath, resref, ext, kind, status, error) "
                            "VALUES (?,?,?,?,?,?,?)", (sid, relpath, resref, ext,
                                                       n.TYPE_NAMES.get(ext, ext), "error", str(ex)))
            return 0
        cur = self.db.execute(
            "INSERT INTO files(source_id, relpath, resref, ext, kind, size, sha256, status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (sid, relpath, resref, ext, n.TYPE_NAMES.get(ext, ext), len(data), sha256(data), "ok"))
        fid = cur.lastrowid
        if len(resref) > 16:
            self.issue("error", "name_too_long", f"{resref}.{ext}",
                       f"'{resref}.{ext}' has a {len(resref)}-character name; NWN resource names are limited "
                       "to 16 characters, so the game/toolset cannot load it")
        self.resources[f"{resref}.{ext}"].append((sid, fid))
        fnode = self.file_node(resref, ext, fid)
        self.db.execute("UPDATE files SET node=? WHERE id=?", (fnode, fid))
        self.file_nodes[f"{resref}.{ext}"] = fnode
        # _cur_tokens: words in this file that might be other files' names (linked later by link_names). GFF and
        # .nss files set it in their own indexer from fields/literals only; other scannable types use every word.
        self._cur_tokens = None
        if ext in SCAN_EXTS and ext not in n.GFF_EXTENSIONS and ext != "nss":
            self._cur_tokens = {t.decode("ascii").lower() for t in TOKEN_RE.findall(data)}
        self.stats[ext] += 1
        try:
            if ext in n.GFF_EXTENSIONS:
                self.index_gff(fid, resref, ext, data)
            elif ext == "nss":
                self.index_nss(fid, resref, data)
            elif ext == "ncs":
                self.node(f"script:{resref}", "script", resref, in_module=1)
            elif ext == "2da":
                self.index_2da(fid, resref, data)
            elif ext == "mdl":
                self.index_mdl(fid, resref, data)
            elif ext == "hak":
                self.node(f"hak:{resref}", "hak", resref, file_id=fid, in_module=1)
        except Exception as ex:  # keep going; record the problem
            self.db.execute("UPDATE files SET status='error', error=? WHERE id=?", (str(ex), fid))
            self.issue("error", "parse_error", fnode, f"{resref}.{ext}: {ex}")
            # fall back to a raw word scan so names inside a damaged file still count as used (rule: keep if unsure)
            self._cur_tokens = {t.decode("latin-1").lower() for t in TOKEN_RE.findall(data)}
        if self._cur_tokens:
            self._cur_tokens.discard(resref)
            # resource names are <=16 chars: anything longer can never be a name reference
            ov = int(self._cur_kind == "override")      # from an override copy: link_names attributes the edge
            self.token_rows.extend((fnode, t, ov) for t in self._cur_tokens if len(t) <= 16)
            self._cur_tokens = None
            if len(self.token_rows) > 200000:     # write in batches to keep memory bounded on big haks
                self.flush_fields()
        return len(data)

    # ---- GFF ----
    def index_gff(self, fid, resref, ext, data):
        """Index a GFF file: JSON copy (json/), content hash, one fields row per leaf, talk-table references, name
        tokens, then the type-specific reader (blueprint, area, dialogue, journal, module.ifo). Raises on a
        damaged file (load_file records it)."""
        root = n.read_gff(data)
        j = n.gff_to_json(root)
        if self.write_json and self.wins(f"{resref}.{ext}"):
            d = os.path.join(self.out_dir, "json")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"{resref}.{ext}.json"), "w", encoding="utf-8") as fh:
                json.dump(j, fh, indent=1, ensure_ascii=False)
        # identity-agnostic content hash (for duplicate detection): two blueprints that differ only in their own
        # name, toolset comment or palette category hash the same. Only top-level keys are dropped.
        ident = {k: v for k, v in j.items() if k not in ("TemplateResRef", "Comment", "PaletteID", "ResRef")}
        chash = sha256(json.dumps(ident, sort_keys=True).encode())
        self.db.execute("UPDATE files SET content_hash=? WHERE id=?", (chash, fid))
        toks = set()
        for path, label, ftype, value, _parent in n.iter_gff_leaves(root):
            self.field_rows.append((fid, path, label, n.TYPE_LABELS[ftype], n.leaf_to_text(ftype, value, self.tlk)))
            if ftype == n.CEXOLOCSTRING and value.strref != n.BAD_STRREF:
                # 0xFFFFFFFF = "no talk-table entry"; a number at or above 0x01000000 points into the custom .tlk
                self.strref_rows.append((fid, path, value.strref, int(value.strref >= n.CUSTOM_TLK_BIT),
                                         int(any(t for t in value.entries.values())), self.tlk.status(value.strref)))
                both = locstring_both(value, self.tlk)
                if both:
                    self.locstr_rows.append((fid, path, value.strref) + both)
            if ext == "ifo" and label in IFO_NOT_NAMES:
                continue    # hak and talk-table names: not mentions of files (a hak's own readme can share its name)
            if (ftype == n.RESREF or (ftype == n.CEXOSTRING and not re.search(r"\s", value))) and value:
                # prose (comments, messages) is not a name: "Improper use of item!" doesn't use item.uti
                toks.update(t.decode("latin-1").lower() for t in TOKEN_RE.findall(value.encode("latin-1", "replace")))
        self._cur_tokens = toks
        if len(self.field_rows) > 50000:     # write in batches to keep memory bounded
            self.flush_fields()

        if ext in BLUEPRINT_EXTS:
            self.index_blueprint(fid, resref, ext, root)
        elif ext in ("git", "are", "gic"):
            self.index_area_part(fid, resref, ext, root)
        elif ext == "dlg":
            self.index_dlg(fid, resref, root)
        elif ext == "jrl":
            self.index_jrl(fid, resref, root)
        elif ext == "ifo":
            self.index_ifo(fid, root)

    def flush_fields(self):
        """Write the buffered fields, strrefs and tokens rows to the database (not committed here)."""
        self.db.executemany("INSERT INTO fields VALUES (?,?,?,?,?)", self.field_rows)
        self.field_rows = []
        self.db.executemany("INSERT INTO strrefs VALUES (?,?,?,?,?,?)", self.strref_rows)
        self.strref_rows = []
        self.db.executemany("INSERT INTO locstrings VALUES (?,?,?,?,?,?)", self.locstr_rows)
        self.locstr_rows = []
        self.db.executemany("INSERT INTO tokens VALUES (?,?,?)", self.token_rows)
        self.token_rows = []

    def obj_name(self, s: n.GffStruct) -> str:
        """Display name of an object struct. The label differs by type (e.g. items LocalizedName, placeables and
        doors LocName, areas Name, creatures FirstName + LastName); "" when there is none."""
        for lab in ("LocalizedName", "LocName", "Name"):
            if lab in s:
                t = self.text(s.get(lab))
                if t:
                    return t
        if "FirstName" in s:
            return (self.text(s.get("FirstName")) + " " + self.text(s.get("LastName"))).strip()
        return ""

    def scan_struct_refs(self, owner, s: n.GffStruct, path: str, dlg=False):
        """Record script/conversation/tag references held directly by this struct.

        owner: node id the edges start from. path: GFF path of s (used as the edges' via). dlg: s is part of a
        .dlg, where Script/Active are node scripts rather than object events. Nested structs are not walked here;
        callers iterate them. VarTable string values are queued for resolve_literals."""
        for label, f in s.fields.items():
            via = f"{path}/{label}" if path else label
            if f.type == n.RESREF:
                v = f.value.lower()
                if not v:
                    continue
                if dlg and label in DLG_SCRIPT_LABELS:
                    self.edge(owner, self.node(f"script:{v}", "script", v), "dlg_script", via)
                elif SCRIPT_LABEL_RE.match(label) or label in ("EndConversation", "EndConverAbort"):
                    self.edge(owner, self.node(f"script:{v}", "script", v), "event_script", via)
                elif label == "Conversation":
                    self.edge(owner, self.node(f"dlg:{v}", "conversation", v), "uses_conversation", via)
            elif f.type == n.CEXOSTRING and f.value:
                v = f.value
                # KeyName: tag of the key that opens a door/placeable; LinkedTo: tag of a transition's destination
                if label == "KeyName":
                    self.edge(owner, self.node(f"tag:{v}", "tag", v), "key_tag", via)
                elif label == "LinkedTo":
                    self.edge(owner, self.node(f"tag:{v}", "tag", v), "transition_tag", via)
        # variables stored on the object (VarTable)
        for var in s.get("VarTable", []) or []:
            vname = var.get("Name", "")
            val = var.get("Value")
            if isinstance(val, str) and val:
                self.pending_literals.append((owner, 0, "VarTable:" + vname, val, self._cur_kind == "override"))
                # BioWare's tag-based item scripting (x2_inc_switches) runs the script named <this prefix> + item tag
                if vname == "MODULE_VAR_TAGBASED_SCRIPT_PREFIX":
                    self.tagbased_prefixes.add(val.lower())
                    if self._cur_kind != "override":
                        self.prefix_mod.add(val.lower())
                # short values like "spawn_" or variables named *PREFIX*/*SUFFIX* are probably glued onto names
                if 2 <= len(val) <= 16 and (val.endswith("_") or val.startswith("_") or
                                            re.search(r"PREFIX|SUFFIX", vname, re.I)):
                    self.concat_literals.append((owner, 0, "VarTable:" + vname, val))

    def register_tag(self, node, tag):
        """Note that node carries tag: a tag_provider edge tag -> node (tags are not unique in NWN). Remembers whether
        a copy other than an override folder's carried it (tag_mod), for the tag-based script edges' attribution."""
        if tag:
            self.tags[tag].add(node)
            if self._cur_kind != "override":
                self.tag_mod.add(tag + "\t" + node)
            self.edge(self.node(f"tag:{tag}", "tag", tag), node, "tag_provider", "Tag")

    def index_blueprint(self, fid, resref, ext, root):
        """Blueprint (.uti/.utc/...): objects row, tag, script fields in every struct, inventory items (inventory
        edges, equipped ones also in equips) and, for encounters, the creatures they spawn."""
        cls = EXT_CLASS[ext]
        tag = root.get("Tag", "") or ""
        name = self.obj_name(root)
        nid = self.node(f"bp:{resref}.{ext}", "blueprint", f"{resref}.{ext}",
                        f"{name} [{resref}.{ext}]" if name else f"{resref}.{ext}", fid, 1)
        self.db.execute("INSERT INTO objects(file_id,node,class,is_blueprint,resref,template,tag,name,path) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (fid, nid, cls, 1, resref, resref, tag, name, ""))
        self.register_tag(nid, tag)
        for path, s in n.iter_gff_structs(root):
            self.scan_struct_refs(nid, s, path)
            for lab, tgt_ext, kind in (("InventoryRes", "uti", "inventory"),
                                       ("EquippedRes", "uti", "inventory")):
                v = (s.get(lab) or "").lower()
                if v:
                    self.edge(nid, self.node(f"bp:{v}.{tgt_ext}", "blueprint", f"{v}.{tgt_ext}"),
                              kind, f"{path}/{lab}")
                    if lab == "EquippedRes":
                        self.db.execute("INSERT INTO equips VALUES (?,?,?,?)", (nid, v, s.sid, 0))
            # an encounter's CreatureList[i]/ResRef names the creature blueprint it spawns
            if ext == "ute" and "/CreatureList" in "/" + path and s.get("ResRef"):
                v = s.get("ResRef").lower()
                self.edge(nid, self.node(f"bp:{v}.utc", "blueprint", f"{v}.utc"), "spawns", f"{path}/ResRef")

    def index_area_part(self, fid, resref, ext, root):
        """One of an area's three files, all mapped to the node area:<resref>.

        .are (static: name, tag, tileset, area event scripts), .git (the placed objects, walked through
        GIT_LIST_CLASS) and .gic (toolset comments only: just marks the area as present)."""
        anode = f"area:{resref}"
        if ext == "are":
            name = self.text(root.get("Name"))
            self.node(anode, "area", resref, f"{name} [{resref}]" if name else resref, fid, 1)
            self.scan_struct_refs(anode, root, "")
            tag = root.get("Tag", "")
            self.register_tag(anode, tag)
            ts = (root.get("Tileset") or "").lower()
            if ts:
                self.edge(anode, self.node(f"set:{ts}", "tileset", ts), "template", "Tileset")
            return
        self.node(anode, "area", resref, in_module=1)
        if ext != "git":
            return
        self.scan_struct_refs(anode, root, "")  # AreaProperties etc.
        # walk instance lists
        for list_label, (cls, bp_ext) in GIT_LIST_CLASS.items():
            for i, inst in enumerate(root.get(list_label, []) or []):
                self.index_instance(fid, resref, inst, f"{list_label}[{i}]", cls, bp_ext, anode)

    def index_instance(self, fid, area, s, path, cls, bp_ext, parent_node):
        """One placed object of a .git (or an item copy inside one), recursively for nested inventories.

        area: area resref. s: the instance struct. path: its GFF path in the .git (part of the node id, so it is
        unique within the area). cls / bp_ext: object class and blueprint extension. parent_node: the area or the
        object holding this one (contains edge)."""
        tpl = (s.get("TemplateResRef") or "").lower()
        tag = s.get("Tag", "") or ""
        name = self.obj_name(s)
        nid = f"inst:{area}:{path}"
        label = f"{cls} '{name or tag or tpl}' in {area}"
        self.node(nid, "instance", f"{area}:{path}", label, fid, 1)
        # position: XPosition/YPosition/ZPosition, else plain X/Y/Z, else None (e.g. an item inside an inventory)
        x = s.get("XPosition", s.get("X"))
        y = s.get("YPosition", s.get("Y"))
        z = s.get("ZPosition", s.get("Z"))
        self.db.execute("INSERT INTO objects(file_id,node,class,is_blueprint,resref,template,tag,name,area,"
                        "container,path,x,y,z) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (fid, nid, cls, 0, None, tpl, tag, name, area, parent_node, path, x, y, z))
        self.edge(parent_node, nid, "contains", path)
        if tpl:
            self.edge(nid, self.node(f"bp:{tpl}.{bp_ext}", "blueprint", f"{tpl}.{bp_ext}"), "template",
                      "TemplateResRef")
        self.register_tag(nid, tag)
        self.scan_struct_refs(nid, s, path)
        # nested inventories (full item copies inside creatures/placeables/stores)
        for lab in ("ItemList", "Equip_ItemList"):
            for k, it in enumerate(s.get(lab, []) or []):
                # a full item struct (has TemplateResRef) is its own instance; otherwise the entry only names a
                # blueprint (InventoryRes / EquippedRes) and becomes an inventory edge
                if "TemplateResRef" in it:
                    self.index_instance(fid, area, it, f"{path}/{lab}[{k}]", "item", "uti", nid)
                    if lab == "Equip_ItemList":
                        self.db.execute("INSERT INTO equips VALUES (?,?,?,?)",
                                        (nid, (it.get("TemplateResRef") or "").lower(), it.sid, 1))
                elif it.get("InventoryRes") or it.get("EquippedRes"):
                    v = (it.get("InventoryRes") or it.get("EquippedRes")).lower()
                    self.edge(nid, self.node(f"bp:{v}.uti", "blueprint", f"{v}.uti"), "inventory", f"{path}/{lab}[{k}]")
                    if lab == "Equip_ItemList":
                        self.db.execute("INSERT INTO equips VALUES (?,?,?,?)", (nid, v, it.sid, 0))
        for k, page in enumerate(s.get("StoreList", []) or []):    # a store's pages (armour, weapons ...) of items
            for m, it in enumerate(page.get("ItemList", []) or []):
                sub = f"{path}/StoreList[{k}]/ItemList[{m}]"
                if "TemplateResRef" in it:
                    self.index_instance(fid, area, it, sub, "item", "uti", nid)
                elif it.get("InventoryRes"):
                    v = it.get("InventoryRes").lower()
                    self.edge(nid, self.node(f"bp:{v}.uti", "blueprint", f"{v}.uti"), "inventory", sub)
        for k, cr in enumerate(s.get("CreatureList", []) or []):    # a placed encounter: the creatures it spawns
            v = (cr.get("ResRef") or "").lower()
            if v:
                self.edge(nid, self.node(f"bp:{v}.utc", "blueprint", f"{v}.utc"), "spawns",
                          f"{path}/CreatureList[{k}]")

    def index_dlg(self, fid, resref, root):
        """Conversation (.dlg): node/link scripts, journal updates, speaker tags, script parameters (queued for
        resolve_literals), a conversations row with its size, and the readable tree in conversations/."""
        nid = self.node(f"dlg:{resref}", "conversation", resref, file_id=fid, in_module=1)
        entries = root.get("EntryList", []) or []
        replies = root.get("ReplyList", []) or []
        starts = root.get("StartingList", []) or []
        words = 0
        for path, s in n.iter_gff_structs(root):
            self.scan_struct_refs(nid, s, path, dlg=True)
            q = s.get("Quest")
            if q:
                self.edge(nid, self.node(f"quest:{q}", "quest", q), "quest_ref", f"{path}/Quest")
            sp = s.get("Speaker")
            if sp:
                self.edge(nid, self.node(f"tag:{sp}", "tag", sp), "speaker_tag", f"{path}/Speaker")
            # EE dialogue script parameters (Key/Value pairs the script reads with GetScriptParam): a value may be
            # a name (a variable, a tag, a script ...), so it is resolved like a script literal
            for plist in ("ActionParams", "ConditionParams"):
                for prm in s.get(plist, []) or []:
                    val = prm.get("Value")
                    if isinstance(val, str) and val:
                        self.pending_literals.append((nid, 0, f"{plist}:{prm.get('Key', '')}", val,
                                                      self._cur_kind == "override"))
            if "Text" in s:
                words += len(self.text(s.get("Text")).split())
        self.db.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?)",
                        (fid, resref, len(entries), len(replies), len(starts), words))
        if self.wins(f"{resref}.dlg"):
            self.render_dlg(resref, root, entries, replies, starts)

    def render_dlg(self, resref, root, entries, replies, starts):
        """Write conversations/<resref>.md: the dialogue as an indented tree from each starting line, then the
        nodes no start reaches. Entries (E) are NPC lines, replies (R) PC lines; they alternate down the tree.
        index_dlg calls it only for the copy of a conversation that the game uses (see wins)."""
        d = os.path.join(self.out_dir, "conversations")
        os.makedirs(d, exist_ok=True)
        lines = [f"# Conversation `{resref}`", ""]
        for lab in ("EndConversation", "EndConverAbort"):
            if root.get(lab):
                lines.append(f"- {lab}: `{root.get(lab)}`")
        lines.append("")
        lines.append("Legend: **NPC** lines and **PC** replies; `if:` = condition script, "
                     "`do:` = action script, `quest:` = journal update, `→ link` = jumps to an existing node.")
        lines.append("")
        seen = set()

        def fmt(node, kind, idx, link):
            """One Markdown line for a dialogue node: speaker, [E/R index], text, then its condition (from the
            link that leads to it), action script and journal update."""
            t = self.text(node.get("Text")).replace("\n", " ")
            spk = node.get("Speaker") or ""
            who = "PC" if kind == "R" else (f"NPC({spk})" if spk else "NPC")
            extra = []
            if link.get("Active"):
                extra.append(f"if:`{link.get('Active')}`")
            if node.get("Script"):
                extra.append(f"do:`{node.get('Script')}`")
            if node.get("Quest"):
                extra.append(f"quest:`{node.get('Quest')}`#{node.get('QuestEntry')}")
            return f"**{who}** [{kind}{idx}] {t or '(continue)'}" + (("  — " + " ".join(extra)) if extra else "")

        def walk(kind, idx, link, depth):
            """Print node idx of list kind ("E" or "R") reached through link, then its children."""
            if depth > 60:          # guard against runaway depth (Python recursion limit) in a malformed file
                return
            lst = entries if kind == "E" else replies
            if idx >= len(lst):
                lines.append("  " * depth + f"- ⚠ broken link to {kind}{idx}")
                return
            node = lst[idx]
            # IsChild=1 marks a link that points back to a node owned elsewhere in the tree (BioWare dialogue
            # format); a node already printed is also shown as a link, which stops loops
            if link.get("IsChild") or (kind, idx) in seen:
                t = self.text(node.get("Text"))[:60].replace("\n", " ")
                cond = f" if:`{link.get('Active')}`" if link.get("Active") else ""
                lines.append("  " * depth + f"- → link to [{kind}{idx}] {t}{cond}")
                return
            seen.add((kind, idx))
            lines.append("  " * depth + "- " + fmt(node, kind, idx, link))
            child_list = node.get("RepliesList" if kind == "E" else "EntriesList", []) or []
            for ch in child_list:
                walk("R" if kind == "E" else "E", ch.get("Index", 0), ch, depth + 1)

        for st in starts:
            walk("E", st.get("Index", 0), st, 0)
        unreached = [("E", i) for i in range(len(entries)) if ("E", i) not in seen] + \
                    [("R", i) for i in range(len(replies)) if ("R", i) not in seen]
        if unreached:
            lines += ["", f"## Not reached from the start ({len(unreached)} node(s))", "",
                      "These nodes exist in the file but no path from a starting line leads to them (or they are "
                      "only reached through links shown above as → link). Orphans here are usually leftovers.", ""]
            for kind, idx in unreached:
                node = (entries if kind == "E" else replies)[idx]
                lines.append("- " + fmt(node, kind, idx, {}))
        with open(os.path.join(d, f"{resref}.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def index_jrl(self, fid, resref, root):
        """Journal (.jrl): one quests row and quest:<tag> node per category, one quest_entries row per entry."""
        for cat in root.get("Categories", []) or []:
            tag = cat.get("Tag", "")
            name = self.text(cat.get("Name"))
            ents = cat.get("EntryList", []) or []
            self.db.execute("INSERT INTO quests VALUES (?,?,?,?)", (tag, name, fid, len(ents)))
            qn = self.node(f"quest:{tag}", "quest", tag, f"{name} [{tag}]", fid, 1)
            # the .jrl's own node (type "file", created by file_node when the file was loaded)
            self.edge(qn, self.node(f"file:{resref}.jrl", "file", f"{resref}.jrl", file_id=fid, in_module=1),
                      "template", "Categories")
            for e in ents:
                self.db.execute("INSERT INTO quest_entries VALUES (?,?,?,?)",
                                (tag, e.get("ID"), self.text(e.get("Text")), e.get("End", 0)))

    def index_ifo(self, fid, root):
        """module.ifo: module name, module event scripts, area list and entry area, hak list, custom talk table
        name (into meta), and the module's VarTable strings (queued like any other VarTable)."""
        mod = self.node("module", "module", "module", "MODULE (module.ifo)", fid, 1)
        name = self.text(root.get("Mod_Name"))
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('module_name', ?)", (name,))
        for label, f in root.fields.items():
            if f.type == n.RESREF and f.value and label.startswith("Mod_On"):
                self.edge(mod, self.node(f"script:{f.value.lower()}", "script", f.value.lower()), "module_event", label)
        for a in root.get("Mod_Area_list", []) or []:
            v = (a.get("Area_Name") or "").lower()
            if v:
                self.edge(mod, self.node(f"area:{v}", "area", v), "module_area", "Mod_Area_list")
        ea = (root.get("Mod_Entry_Area") or "").lower()
        if ea:
            self.edge(mod, self.node(f"area:{ea}", "area", ea), "module_area", "Mod_Entry_Area")
        # Mod_HakList is the list form (first listed wins in game); a single top-level Mod_Hak is the older form
        haks = [h.get("Mod_Hak") for h in (root.get("Mod_HakList", []) or []) if h.get("Mod_Hak")]
        if root.get("Mod_Hak"):
            haks.append(root.get("Mod_Hak"))
        for h in haks:
            self.edge(mod, self.node(f"hak:{h.lower()}", "hak", h.lower()), "hak", "Mod_HakList")
        tlk = root.get("Mod_CustomTlk")
        if tlk:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('custom_tlk', ?)", (tlk,))
        for var in root.get("VarTable", []) or []:
            val = var.get("Value")
            if isinstance(val, str) and val:
                self.pending_literals.append((mod, 0, "VarTable:" + var.get("Name", ""), val, self._cur_kind == "override"))
                if var.get("Name") == "MODULE_VAR_TAGBASED_SCRIPT_PREFIX":
                    self.tagbased_prefixes.add(val.lower())
                    if self._cur_kind != "override":
                        self.prefix_mod.add(val.lower())
                if 2 <= len(val) <= 16 and (val.endswith("_") or val.startswith("_") or
                                            re.search(r"PREFIX|SUFFIX", var.get("Name", ""), re.I)):
                    self.concat_literals.append(("module", 0, "VarTable:" + var.get("Name", ""), val))

    # ---- scripts ----
    def index_nss(self, fid, resref, data):
        """Script source (.nss): scripts row, include edges, and the string literals (queued for resolve_literals).

        Also collects what is needed to spot names built at run time: string constants, identifiers glued with
        "+", the blueprint type of CreateObject calls, and module helper functions that pass a string parameter on
        to CreateObject / ExecuteScript / a conversation call ("wrappers"). Text-pattern based, not a compiler."""
        # lossless (nwnlib.decode_text): the build writes these sources back for the compiler (encode_text gives the
        # exact bytes again), and nwn_ncs compares their text with the compiled strings decoded the same way
        src = n.decode_text(data)
        code, includes, literals = lex_nss(src)
        # the engine runs main() for event/action scripts and StartingConditional() for dialogue conditions;
        # a script with neither is an include library
        # looked for outside string literals: a library that builds a script chunk ("void main() {" + ... for
        # ExecuteScriptChunk, as the NUI framework's nui_i_main does) is still an include (a tester's report)
        bare = STRING_LIT_RE.sub('""', code)
        has_main = bool(re.search(r"\bvoid\s+main\s*\(", bare))
        has_sc = bool(re.search(r"\bint\s+StartingConditional\s*\(", bare))
        norm = normalise_code(code)
        nh = sha256(norm.encode())
        self.db.execute("UPDATE files SET content_hash=? WHERE id=?", (nh, fid))
        # function definitions: a line starting with a NWScript return type, a name, a parameter list and "{"
        # (a prototype ends with ";" and is not counted), e.g. "int GetIsBoss(object o) {" -> GetIsBoss
        defined = sorted(set(re.findall(
            r"^\s*(?:void|int|float|string|object|location|effect|itemproperty|vector|talent|event|json|sqlquery|cassowary|struct\s+\w+)\s+(\w+)\s*\([^;{]*\)\s*\{",
            code, re.M)))
        calls = defaultdict(int)
        # calls: a capitalised name followed by "(" - engine functions and most module functions use this style
        for m in re.finditer(r"\b([A-Z][A-Za-z0-9_]+)\s*\(", code):
            calls[m.group(1)] += 1
        self.db.execute("INSERT INTO scripts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (fid, resref, int(has_main), int(has_sc), src.count("\n") + 1, nh, 0, src,
                         header_comment(src), ",".join(defined), json.dumps(calls)))
        role = "event/action" if has_main else ("condition" if has_sc else "include/library")
        sn = self.node(f"script:{resref}", "script", resref, f"{resref}.nss ({role})", fid, 1)
        for line, inc in includes:
            self.edge(sn, self.node(f"script:{inc}", "script", inc), "include", f"line {line}")
        toks = {inc for _, inc in includes}
        # string constants / variables are often glued onto names later (const string PFX = "evt_")
        # helper functions that pass a string parameter on to a create / run / talk call, e.g.
        #   void SelectLegacyHide(object oPC, string sHideRef) { ... CreateItemOnObject(sHideRef, oPC, 1); }
        # then SelectLegacyHide(oPC, "pchide_x") creates pchide_x (followed one level deep)
        # a function definition: return type, name, "(parameters)" without nested brackets, then "{"
        for m in re.finditer(r"\b(?:void|object|int|string|float)\s+([A-Za-z_]\w*)\s*\(([^()]*)\)\s*\{", code):
            fname = m.group(1)
            params = re.findall(r"\bstring\s+([A-Za-z_]\w*)", m.group(2))
            if not params or fname in FUNC_KIND:
                continue
            # the body runs to the matching "}" (comments are already removed; braces inside strings would
            # miscount, which only shortens or lengthens the text searched below)
            depth, j = 1, m.end()
            while j < len(code) and depth:
                depth += {"{": 1, "}": -1}.get(code[j], 0)
                j += 1
            body = code[m.end():j]
            for call, kind_ in (("CreateItemOnObject", "blueprint"), ("CreateObject", "blueprint"),
                                ("ExecuteScript", "script"), ("ActionStartConversation", "conversation"),
                                ("BeginConversation", "conversation")):
                # the call's arguments (up to the next ";") mention one of the string parameters
                for cm in re.finditer(r"\b" + call + r"\s*\(([^;]*)", body):
                    if any(re.search(r"\b" + re.escape(p_) + r"\b", cm.group(1)) for p_ in params):
                        self.wrappers.setdefault(fname, kind_)
        # identifiers glued into names: X + ..., ... + X, X += ..., and anything assigned into those (Y = X; Y += ...)
        #   first pattern: "sPfx + ..." and "sRes += ..." (but not "i++"); second: "... + sPfx" and "... += sPfx"
        glued = set(re.findall(r"\b([A-Za-z_]\w*)\s*\+(?![+])", code)) | set(re.findall(r"\+=?\s*([A-Za-z_]\w*)\b", code))
        assigns = re.findall(r"\b([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\s*;", code)    # "sRes = sPfx;" -> (sRes, sPfx)
        for _ in range(3):      # follow chains of plain assignments up to three steps back
            glued |= {rhs for lhs, rhs in assigns if lhs in glued}
        self.glued_idents |= glued
        # 'string sPfx = "evt_";' or 'sPfx = "evt_";' - a short text given to a variable or constant
        for m in re.finditer(r'\b(?:string\s+)?([A-Za-z_]\w*)\s*=\s*"([^"\n]{2,24})"\s*;', code):
            var, val = m.group(1), m.group(2)
            line_ = code[:m.start()].count("\n") + 1
            if var in glued:      # glued in this script (the common case)
                self.concat_literals.append((resref, line_, "string constant", val))
            elif m.group(0).startswith("string") and code[max(0, m.start() - 8):m.start()].rstrip().endswith("const"):
                self.str_consts.append((resref, line_, var, val))   # maybe glued in another script (an include constant)
        # the tag-based script prefix set by a script, either standard way (x2_inc_switches):
        #   SetLocalString(oMod, "MODULE_VAR_TAGBASED_SCRIPT_PREFIX", "i_")  ->  "i_"
        #   SetUserDefinedItemEventPrefix("i_")                              ->  "i_"  (sets that same variable)
        # A prefix that is not a literal can't be known, so it is recorded: the analysis then keeps every script
        # named <something><item tag> for review. The include that defines SetUserDefinedItemEventPrefix itself
        # (x2_inc_switches, if a module or hak ships a copy) only passes its parameter on, so it is not a use.
        if not re.search(r"\bvoid\s+SetUserDefinedItemEventPrefix\s*\([^)]*\)\s*\{", code):
            for m in re.finditer(r'(?:\bSetLocalString\s*\([^;]*?"MODULE_VAR_TAGBASED_SCRIPT_PREFIX"\s*,|'
                                 r'(?<!void )\bSetUserDefinedItemEventPrefix\s*\()\s*([^;]*?)\s*\)\s*;', code):
                lit = re.fullmatch(r'"([^"]*)"', m.group(1))
                if lit:
                    self.tagbased_prefixes.add(lit.group(1).lower())
                    if self._cur_kind != "override":
                        self.prefix_mod.add(lit.group(1).lower())
                else:
                    self.tagbased_unknown.append(f"{resref} line {code[:m.start()].count(chr(10)) + 1}")
        # CreateObject / CreateItemOnObject whose blueprint name is neither a "literal" nor glued from pieces (those
        # are handled as runtime name pieces): a variable or a call such as NWNX_SQL_ReadDataInActiveRow(0) can name
        # ANY blueprint of that type - a PW's storage chest or bank recreating items from saved resrefs. Recorded
        # as (script, line, blueprint ext or "*" when the object type is not a constant, call text).
        for m in re.finditer(r"\b(CreateObject|CreateItemOnObject)\s*\(", code):
            if re.search(r"\b(object|void)\s*$", code[max(0, m.start() - 12):m.start()]):
                continue                     # the function's own declaration (nwscript.nss), not a call
            args = call_args(code, m.end())
            name_arg = args[1] if m.group(1) == "CreateObject" and len(args) > 1 else (args[0] if args else "")
            if not name_arg or re.fullmatch(r'"[^"]*"', name_arg) or "+" in re.sub(r'"[^"]*"', "", name_arg):
                continue
            if m.group(1) == "CreateItemOnObject":
                ext_ = "uti"
            else:
                mt = re.fullmatch(r"OBJECT_TYPE_(\w+)", args[0])
                ext_ = OBJECT_TYPE_EXT.get(mt.group(1), "*") if mt else "*"
            self.dynamic_creates.append((resref, code[:m.start()].count("\n") + 1, ext_,
                                         f"{m.group(1)}({', '.join(args)[:60]})"))
        code_lines = None
        for line, func, lit, concat in literals:
            # CreateObject(OBJECT_TYPE_PLACEABLE, "x", ...): the object type on the same line says which blueprint
            # extension "x" refers to (x.utp rather than x.utc)
            if func == "CreateObject" and not concat:
                code_lines = code_lines or code.split("\n")
                here = code_lines[line - 1] if 0 < line <= len(code_lines) else ""
                mt = re.search(r"OBJECT_TYPE_(\w+)", here)
                if not mt and "CreateObject" not in here:
                    # the call is written over several lines (BioWare's own style: the type on the line of
                    # CreateObject(, the name on the next) - go back to the line that opens the call
                    for back in range(line - 2, max(-1, line - 7), -1):
                        if "CreateObject" in code_lines[back]:
                            # the last call opened before the name (two calls on that line: the nearer one)
                            found = list(re.finditer(r"CreateObject\s*\(\s*(?:OBJECT_TYPE_(\w+))?",
                                                     " ".join(code_lines[back:line - 1])))
                            mt = found[-1] if found and found[-1].group(1) else None
                            break
                ext_ = OBJECT_TYPE_EXT.get(mt.group(1) if mt else "")
                if ext_:
                    self.obj_types[(sn, line, lit.lower())] = ext_
            if not re.search(r"\s", lit):          # a message or sentence is not a resource name
                toks.update(t.decode("latin-1").lower() for t in TOKEN_RE.findall(lit.encode("latin-1", "replace")))
            if concat:
                self.concat_keys.add((sn, line, lit))
                if len(lit) >= 2:
                    self.concat_literals.append((resref, line, func or "", lit))
                continue  # a piece of a name built at runtime - not a reference by itself
            if func and func.startswith("SetLocalString") and 2 <= len(lit) <= 16 and \
                    (lit.endswith("_") or lit.startswith("_")):
                self.concat_literals.append((resref, line, func, lit))  # e.g. "spawn_" kept in a variable
            self.pending_literals.append((sn, line, func or "", lit, self._cur_kind == "override"))
        self._cur_tokens = toks

    def resolve_literals(self):
        """Classify script string literals once all resources/tags are known.

        Turns every queued string (pending_literals) into an edge: typed by the call it is passed to (FUNC_KIND,
        a module wrapper, a Set/Get variable function), or, when the call says nothing, only if it exactly matches
        a known tag, script, quest, conversation or blueprint name (kind ends in "?"). Writes script_literals for
        strings owned by scripts. Run once, from post_process, after every source is loaded."""
        # include constants glued onto names in some other script: const string PFX = "oldmine"; (elsewhere) s = PFX; s += x
        for script_, line_, var, val in self.str_consts:
            if var in self.glued_idents:
                self.concat_literals.append((script_, line_, "string constant", val))
        known_scripts = {k[:-4] for k in self.resources if k.endswith(".nss") or k.endswith(".ncs")}
        known_bp = defaultdict(list)
        for k in self.resources:
            r, _, e = k.rpartition(".")
            if e in BLUEPRINT_EXTS:
                known_bp[r].append(e)
        known_dlg = {k[:-4] for k in self.resources if k.endswith(".dlg")}
        known_quests = {r[0] for r in self.db.execute("SELECT tag FROM quests")}
        rows = []
        for entry in self.pending_literals:
            owner, line, func, lit = entry[:4]
            ov = bool(entry[4]) if len(entry) > 4 else False     # a checkpoint without the kind: the module's
            if not lit or len(lit) > 64:      # long text is a message, never a name
                continue
            self._cur_kind = "override" if ov else ""     # edge() attributes this literal's edges to its copy
            via = f"line {line}" if line else func     # line 0: a VarTable / dialogue parameter, named by func
            kind = FUNC_KIND.get(func)
            low = lit.lower()
            if not kind and func in self.wrappers:
                # a module helper that passes the name on: only link names that really exist (other string
                # arguments of the helper - messages, tags - must not become 'missing' resources)
                wk = self.wrappers[func]
                if (wk == "blueprint" and low in known_bp) or (wk == "script" and low in known_scripts) or \
                        (wk == "conversation" and low in known_dlg):
                    kind = wk
            if func and VAR_SET_RE.match(func):
                kind = "var_set"
            elif func and VAR_GET_RE.match(func):
                kind = "var_get"
            if kind == "script":
                self.edge(owner, self.node(f"script:{low}", "script", low), "execute_script", via)
            elif kind == "tag":
                self.edge(owner, self.node(f"tag:{lit}", "tag", lit), "tag_ref", via)
            elif kind == "blueprint":
                # the name has no extension: link every blueprint type that exists with it; if none exists, guess
                # from the OBJECT_TYPE_ on the line, else from the call (CreateItemOnObject -> .uti, else .utc)
                # ... and before guessing, the game's own blueprint of that name (plc_portal is the game's .utp)
                typed = self.obj_types.get((owner, line, low))
                guess = "uti" if "Item" in func else "utc"
                # the game's type only for an untyped CreateObject: CreateItemOnObject makes items, whatever else
                # the game has under that name
                exts = (known_bp.get(low) or ([typed] if typed else None)
                        or ([] if "Item" in func else
                            [e for e in sorted(BLUEPRINT_EXTS) if f"{low}.{e}" in self.base_names])
                        or [guess])
                for e in exts:
                    self.edge(owner, self.node(f"bp:{low}.{e}", "blueprint", f"{low}.{e}"), "spawns", via)
            elif kind == "quest":
                self.edge(owner, self.node(f"quest:{lit}", "quest", lit), "quest_ref", via)
            elif kind == "conversation":
                self.edge(owner, self.node(f"dlg:{low}", "conversation", low), "conversation_ref", via)
            elif kind == "2da":
                self.edge(owner, self.node(f"2da:{low}", "2da", low), "2da_ref", via)
            elif kind == "var_set":
                vn = self.node(f"var:{lit}", "variable", lit)
                self.edge(vn, owner, "var_set", via)     # reversed on purpose: variable -> its writer
            elif kind == "var_get":
                vn = self.node(f"var:{lit}", "variable", lit)
                self.edge(owner, vn, "var_read", via)
            else:
                # Untyped literal: link only when it exactly matches something we know.
                kind = None
                if lit in self.tags:
                    self.edge(owner, f"tag:{lit}", "literal_match", via); kind = "tag?"
                elif low in known_scripts and owner.startswith(("bp:", "inst:", "module", "area:")):
                    # a VarTable string naming a script (common pattern)
                    self.edge(owner, self.node(f"script:{low}", "script", low), "execute_script", via); kind = "script?"
                elif lit in known_quests:
                    self.edge(owner, f"quest:{lit}", "quest_ref", via); kind = "quest?"
                elif low in known_dlg:
                    self.edge(owner, f"dlg:{low}", "conversation_ref", via); kind = "conversation?"
                elif low in known_bp:
                    for e in known_bp[low]:
                        self.edge(owner, f"bp:{low}.{e}", "literal_match", via)
                    kind = "blueprint?"
            if owner.startswith("script:"):
                rows.append((owner[7:], line, func, lit, kind))
        self.db.executemany("INSERT INTO script_literals VALUES (?,?,?,?,?)", rows)

    # ---- 2da / models ----
    def index_2da(self, fid, resref, data):
        """2da table: one twoda row per cell and the node 2da:<resref>."""
        t = n.read_2da(data.decode(n.ENCODING, "replace"))
        # the game numbers rows by position and ignores the first column's label (BioWare 2DA doc; neverwinter.nim
        # twoda.nim drops it too), so row = position; hand-merged tables often have labels that drift from it
        rows = [(fid, resref, str(i), c, v, label) for i, (label, vals) in enumerate(t.rows)
                for c, v in zip(t.columns, vals)]
        self.db.executemany("INSERT INTO twoda VALUES (?,?,?,?,?,?)", rows)
        # labels that drift from the position are judged in check_2da_labels, once the base game can be compared
        self.node(f"2da:{resref}", "2da", resref, f"{resref}.2da", fid, 1)

    def check_2da_labels(self):
        """2da_row_label warnings: rows whose first-column label differs from the line position (the game uses the
        position; hand-merged tables often have labels that drift from it, so anything counting by the label points at
        another row). Run once by post_process, from the labels index_2da stored in the twoda table.

        Not reported (a tester's report, 2026-10-28: "this is vanilla behavior"): a label that matches the base game's
        own copy of that 2da at the same line - 43 of the game's 2das have such labels (its cls_bfeat_* tables count
        from 1: row 0 is class level 1) - and a cls_bfeat_* table numbered 1, 2, 3... all the way down, the readable
        convention builders follow for bonus-feat tables. Reads the base game's 2das only when a table drifts.
        Never raises; writes issues only."""
        by_file = {}
        for fid, name, row, label in self.db.execute(
                "SELECT file_id, name, row, MIN(label) FROM twoda GROUP BY file_id, row"):
            by_file.setdefault((fid, name), {})[int(row)] = label
        drifting = [(k, labels) for k, labels in sorted(by_file.items())
                    if any(labels[i] != str(i) for i in labels)]
        if not drifting:
            return
        base, base_labels = None, {}
        row_ = self.db.execute("SELECT value FROM meta WHERE key='nwn_root'").fetchone()
        if row_ and row_[0]:
            try:
                base = n.BaseGame(row_[0])
            except Exception:  # noqa - a damaged install only means nothing to compare with
                base = None

        def labels_of_base(name):
            """[label per line] of the game's own name.2da, or None (not in the game, or unreadable)."""
            if name not in base_labels:
                base_labels[name] = None
                data = base.get(f"{name}.2da") if base else None
                if data:
                    try:
                        base_labels[name] = [label for label, _v in n.read_2da(n.decode_text(data)).rows]
                    except ValueError:
                        pass
            return base_labels[name]
        for (_fid, name), labels in drifting:
            if name.startswith("cls_bfeat_") and all(labels[i] == str(i + 1) for i in labels):
                continue
            bl = labels_of_base(name)
            drift = [(i, labels[i]) for i in sorted(labels) if labels[i] != str(i)
                     and not (bl is not None and i < len(bl) and bl[i] == labels[i])]
            if drift:
                self.issue("warning", "2da_row_label", f"2da:{name}",
                           f"{name}.2da: {len(drift)} row label(s) differ from the row's position, e.g. "
                           + ", ".join(f"line {i} labelled {label!r}" for i, label in drift[:4]) +
                           " - the game uses the position, so anything that counts by the label points at another row")

    def index_mdl(self, fid, resref, data):
        """Model: a models row (format, supermodel, textures as found by nwnlib.scan_mdl) and a template edge to
        its supermodel (a model inherits animations from its supermodel)."""
        info = n.scan_mdl(data)
        # duplicate detection: a model names itself (newmodel / beginmodelgeom, its root node, usually its own
        # texture), so two copies of one head under different names never share bytes. content_hash masks every
        # occurrence of the model's own name (any case) - in a compiled model together with the zero padding after
        # it, since names sit in fixed-size fields - so such copies get the same hash.
        masked = re.sub(re.escape(resref.encode("latin-1", "replace")) + rb"\x00*", b"\x00<self>\x00", data, flags=re.I)
        self.db.execute("UPDATE files SET content_hash=? WHERE id=?", (sha256(masked), fid))
        self.db.execute("INSERT INTO models VALUES (?,?,?,?,?)",
                        (fid, resref, info["format"], info.get("supermodel"),
                         ",".join(info.get("textures", []))))
        mn = self.node(f"model:{resref}", "model", resref, f"{resref}.mdl", fid, 1)
        if info.get("supermodel"):
            self.edge(mn, self.node(f"model:{info['supermodel']}", "model", info["supermodel"]),
                      "template", "setsupermodel")

    # ---- finishing ----
    def link_names(self):
        """Any file that mentions another file's resref by name 'uses' it (conservative).

        Joins the tokens table (words found in each file) against all resource names inside SQLite, adds one
        name_ref edge per (file, mentioned file), then empties tokens. Also adds companion edges (COMPANIONS).
        A false match only makes a file look used, which is the safe direction."""
        by_name = defaultdict(set)
        for res, nd in self.file_nodes.items():
            r, _, e = res.rpartition(".")
            by_name[r].add(nd)
        self.flush_fields()
        # tokens were written to SQLite in batches while indexing (to bound memory), so the match is a join there
        self.db.execute("CREATE TEMP TABLE resnames(name TEXT PRIMARY KEY)")
        self.db.executemany("INSERT OR IGNORE INTO resnames VALUES (?)", ((r,) for r in by_name))
        seen = set()
        # ov = 1 only when every copy of the file that holds the word is an override folder's; the module's own copy
        # naming it makes the use the module's
        for src, t, ov in self.db.execute("SELECT t.node, t.token, MIN(t.ov) FROM tokens t JOIN resnames r "
                                          "ON r.name = t.token GROUP BY t.node, t.token"):
            for dst in by_name[t]:
                if dst != src and (src, dst) not in seen:
                    seen.add((src, dst))
                    self.edge(src, dst, "name_ref", f"mentions '{t}'", ov=bool(ov))
        self.db.execute("DROP TABLE resnames")
        self.db.execute("DELETE FROM tokens")
        for res, nd in self.file_nodes.items():
            r, _, e = res.rpartition(".")
            for ce in COMPANIONS.get(e, ()):
                other = self.file_nodes.get(f"{r}.{ce}")
                if other:
                    self.edge(nd, other, "companion", f"{e} needs {ce}")

    def post_process(self):
        """Finish the index after every source is loaded (run once).

        Resolves literals and names, adds tag-based script edges, marks scripts that have a .ncs, records
        conflicts, decides which nodes exist (in_module), runs validate(), then writes nodes, edges, issues and
        concat_literals, creates the indexes and commits. Writes only index.sqlite."""
        nwn_progress.stage("post", "Linking: saving fields")
        self.flush_fields()
        # every source is read: edges made from here on belong to no source unless they say so (edge(ov=)) - also
        # after a resumed run, where _cur_kind starts empty
        self._cur_kind = ""
        nwn_progress.stage("post", "Linking: script strings")
        self.resolve_literals()
        self._cur_kind = ""
        nwn_progress.stage("post", "Linking: names mentioned inside files")
        self.link_names()
        # a custom talk-table entry with a sound plays that .wav when the line is spoken: a use no GFF field shows
        if self.tlk.custom:
            for i, snd in self.tlk.custom.sounds():
                nd = self.file_nodes.get(f"{snd}.wav")
                if nd:
                    self.edge("module", nd, "name_ref", f"custom talk table entry {i} plays this sound")
        nwn_progress.stage("post", "Linking: tags, conflicts, validation")
        # tag-based scripting: item tag == script name (EE default module events use this)
        scripts = {k[:-4] for k in self.resources if k.endswith(".nss") or k.endswith(".ncs")}
        prefixes = {""} | self.tagbased_prefixes
        # unknown prefixes: a script whose name ends with the item tag (e.g. i_<tag>, x_<tag>): a prefix of 1-4
        # characters ending in "_" and a tag of 4+ characters, so short tags don't match by chance. Every script is
        # filed once under each tag it could serve, so each tag is one lookup instead of a scan of all scripts.
        tag_suffix = defaultdict(set)
        for sc in scripts:
            for cut in range(1, 5):
                if sc[cut - 1:cut] == "_" and len(sc) - cut >= 4:
                    tag_suffix[sc[cut:]].add(sc)
        for tag, nodes in self.tags.items():
            items = [nd for nd in nodes if (nd.startswith("bp:") and nd.endswith(".uti")) or
                     (nd.startswith("inst:") and self.nodes[nd]["label"].startswith("item"))]
            if not items:
                continue
            t = tag.lower()
            # (script, the edge is an override copy's): a prefix only an override's module.ifo or script set makes
            # the edge the override's too (a third adversarial test, 2026-10-30), as does a tag only such a copy carries
            hits = {p + t: p != "" and p not in self.prefix_mod for p in prefixes if p + t in scripts}
            for sc in tag_suffix.get(t, set()):
                hits.setdefault(sc, False)
            for sc, prefix_ov in hits.items():
                for nd in items:
                    self.edge(nd, f"script:{sc}", "tag_based_script",
                              "Tag = script name" if sc == t else f"Tag-based script ('{sc[:len(sc) - len(t)]}' prefix)",
                              ov=prefix_ov or (tag + "\t" + nd) not in self.tag_mod)
        # resref-based item scripts: a module whose item-activation script runs ExecuteScript(GetResRef(oItem), ...)
        # runs the script named after the item's resref (blueprint name), whatever its tag. When any module script does
        # that, an item blueprint and a script of the same name are linked like a tag-based script (comments are
        # removed before matching, so a commented-out call doesn't count)
        runners = []
        for name, src in self.db.execute("SELECT name, source FROM scripts WHERE source LIKE '%GetResRef%'"):
            if src and RESREF_EXEC_RE.search(lex_nss(src)[0]):
                runners.append(name)
        if runners:
            for nd in [x for x in self.nodes if x.startswith("bp:") and x.endswith(".uti")]:
                rr = nd[3:-4]
                if rr in scripts:
                    self.edge(nd, f"script:{rr}", "tag_based_script",
                              f"Resref = script name ({sorted(runners)[0]} runs ExecuteScript(GetResRef(...)))")
        # mark which scripts have compiled .ncs
        for (name,) in self.db.execute("SELECT name FROM scripts").fetchall():
            if f"{name}.ncs" in self.resources:
                self.db.execute("UPDATE scripts SET has_ncs=1 WHERE name=?", (name,))
        # same resource in several sources (module vs hak vs override); listed in source-id (= load) order,
        # e.g. "module | hak:cep2_top" - which copy wins is decided by readers (see the module docstring)
        names = {}
        for sid_, kind_, path_ in self.db.execute("SELECT id, kind, path FROM sources"):
            names[sid_] = source_label(kind_, path_)
        for res, lst in self.resources.items():
            sids = sorted({s for s, _ in lst})
            if len(sids) > 1:
                self.db.execute("INSERT INTO conflicts VALUES (?,?)", (res, " | ".join(names[s] for s in sids)))
        # existence of every node: a node first created as a bare reference exists if some loaded source has it
        # (variables always count as existing: they have no file)
        for nid, nd in self.nodes.items():
            if nd["in_module"]:
                continue
            t = nd["type"]
            nm = nd["name"]
            if t == "script" and (f"{nm}.nss" in self.resources or f"{nm}.ncs" in self.resources):
                nd["in_module"] = 1
            elif t == "blueprint" and nm in self.resources:
                nd["in_module"] = 1
            elif t == "conversation" and f"{nm}.dlg" in self.resources:
                nd["in_module"] = 1
            elif t == "tag" and nm in self.tags:
                nd["in_module"] = 1
            elif t == "variable":
                nd["in_module"] = 1
            elif t == "2da" and f"{nm}.2da" in self.resources:
                nd["in_module"] = 1
        self.validate()
        self.check_2da_labels()
        self.find_missing_elsewhere()
        nwn_progress.stage("post", "Linking: writing the dependency graph")
        self.db.executemany("INSERT INTO nodes VALUES (?,?,?,?,?,?)",
                            [(k, v["type"], v["name"], v["label"], v["file_id"], v["in_module"])
                             for k, v in self.nodes.items()])
        self.db.executemany("INSERT INTO edges VALUES (?,?,?,?)", self.edges)
        self.db.executemany("INSERT INTO override_edges VALUES (?,?)",
                            [tuple(k.split("\t", 1)) for k, v in self.edge_ov.items() if v])
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('skipped_files', ?)", (json.dumps(self.skipped[:500]),))
        # read by nwn_analysis's safe-to-delete stage (see index_nss for what they mean)
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('tagbased_prefix_unknown', ?)",
                        (json.dumps(self.tagbased_unknown[:50]),))
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('dynamic_creates', ?)", (json.dumps(self.dynamic_creates[:500]),))
        if self.skipped:
            self.issue("info", "non_game_files", "module",
                       f"{len(self.skipped)} file(s) in the module folder are not NWN resources and are ignored "
                       f"(not packed into the .mod): " + ", ".join(self.skipped[:6]) +
                       (" …" if len(self.skipped) > 6 else ""))
        self.db.executemany("INSERT INTO issues VALUES (?,?,?,?)", self.issue_rows)
        self.db.executemany("INSERT INTO concat_literals VALUES (?,?,?,?)", self.concat_literals)
        self.db.executescript(INDEXES)
        self.db.commit()

    def _group_compiles(self, group, inc, inc_line):
        """Does a group of scripts that include each other in a loop compile? The official compiler pastes a file
        once: entering a file it is still pasting is an error (INCLUDE RECURSIVE) unless that file has code of its own
        before the #include it stopped at - then it is skipped as already included (checked against the compiler:
        "int A();" before the #include compiles; a comment, blank lines or another #include there doesn't).

        Judged per FILE over the whole group (a strongly connected set of includes, or one file including itself), not
        per reported loop: a file may re-enter the group through an #include the reported loop doesn't use (a includes
        c before b: a -> c -> a fails while a -> b -> c -> a looked fine - an adversarial probe found 6 in 1,800 random
        layouts). Each member must have code above its FIRST #include of any member. That is safe: it can call a loop
        that compiles an error (when a member no script enters first lacks code, or code shares the #include's line),
        never the other way. group: set of script node ids; inc: {node: set of included nodes}; inc_line: {(src, dst):
        first #include line}. Never raises."""
        try:
            for a in group:
                lines = [inc_line.get((a, b)) for b in inc.get(a, ()) if b in group]
                if not lines or None in lines:
                    return False
                first = min(lines)
                row = self.db.execute("SELECT source FROM scripts sc JOIN files f ON f.id=sc.file_id JOIN sources s "
                                      "ON s.id=f.source_id WHERE sc.name=? ORDER BY "
                                      f"s.kind NOT IN ('hak','module'), {n.source_rank_sql()} LIMIT 1",
                                      (a[7:],)).fetchone()
                if not row or not row[0]:
                    return False
                code = lex_nss(row[0])[0].split("\n")[:first - 1]
                if not any(CODE_CHAR.search(ln) and not ln.lstrip("\ufeff \t").startswith("#") for ln in code):
                    return False
            return True
        except Exception:  # noqa - an unreadable source: keep the error
            return False

    @staticmethod
    def _include_groups(inc):
        """{node: frozenset of its group} for every script in an include loop: the strongly connected parts of the
        include graph with more than one member, or one member including itself (Tarjan's algorithm with an explicit
        stack - no recursion limit on deep chains). Never raises on any graph."""
        index, low, onst, st, out, counter = {}, {}, set(), [], {}, [0]
        for root in sorted(inc):
            if root in index:
                continue
            work = [(root, iter(sorted(inc.get(root, ()))))]
            index[root] = low[root] = counter[0]; counter[0] += 1; st.append(root); onst.add(root)
            while work:
                v, it = work[-1]
                w_ = next(it, None)
                if w_ is not None:
                    if w_ not in index:
                        index[w_] = low[w_] = counter[0]; counter[0] += 1; st.append(w_); onst.add(w_)
                        work.append((w_, iter(sorted(inc.get(w_, ())))))
                    elif w_ in onst:
                        low[v] = min(low[v], index[w_])
                    continue
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[v])
                if low[v] == index[v]:
                    comp = []
                    while True:
                        x = st.pop(); onst.discard(x); comp.append(x)
                        if x == v:
                            break
                    if len(comp) > 1 or v in inc.get(v, ()):
                        g = frozenset(comp)
                        for x in comp:
                            out[x] = g
        return out

    def follow_base_includes(self):
        """Read the #include lines of the game's own includes that module scripts reach (x3_inc_horse, x0_i0_spells...)
        from the game's data and record them as include edges, so the graph follows a chain module -> game -> module:
        a tester's library reached its definer only through x3_inc_horse -> ... -> the module's own x0_i0_partywide,
        which showed as "not #included by anything" (an adversarial pass). Only names no hak or module script has
        (theirs win); an override-only name is read from the game too (the players' copy). Sets self.base_read_ok to
        the names read. Never raises; without the game's data it does nothing."""
        self.base_read_ok = set()
        if not self.base_names:
            return
        row = self.db.execute("SELECT value FROM meta WHERE key='nwn_root'").fetchone()
        try:
            game = n.BaseGame(row[0]) if row and row[0] else None
        except Exception:  # noqa - a damaged install only means the chains stay unread
            game = None
        if game is None:
            return
        have = {r[0] for r in self.db.execute(
            "SELECT DISTINCT sc.name FROM scripts sc JOIN files f ON f.id=sc.file_id JOIN sources s "
            "ON s.id=f.source_id WHERE s.kind IN ('hak','module')")}
        todo = sorted({d[7:] for s_, d, k, v in self.edges if k == "include" and d[7:] not in have})
        tried = set()
        while todo:
            name = todo.pop()
            if name in tried or name in have or f"{name}.nss" not in self.base_names:
                continue
            tried.add(name)
            try:
                raw = game.get(name + ".nss")
            except Exception:  # noqa - an unreadable game resource is the same as a missing one
                raw = None
            if not raw:
                continue
            self.base_read_ok.add(name)
            _code, incs, _lits = lex_nss(n.decode_text(raw))
            src = f"script:{name}"
            for line, child in sorted(incs):
                dst = self.node(f"script:{child}", "script", child)
                self.edge(src, dst, "include", f"line {line} (the game's {name}.nss)", ov=False)
                if child not in have:
                    todo.append(child)

    def is_base_script(self, name):
        """True if script name comes with the base game: from the KEY index when it was read, else by name prefix."""
        if self.base_names:
            return f"{name}.ncs" in self.base_names or f"{name}.nss" in self.base_names
        return name.startswith(BASE_GAME_PREFIXES)

    OTHER_MODS_MAX = 12       # other module files beside the analysed one whose key tables are read (step 2b)

    def find_missing_elsewhere(self):
        """For blueprints that something spawns, gives or places but no loaded source holds, look where a builder may
        still have them and record the places in meta found_elsewhere ({"name.ext": ["place", ...]}).

        Why (a tester's report on 1.5.4): items the toolset palette showed were reported as missing blueprints. The
        game only loads the module, the haks module.ifo lists and the base game, so the error stands; but a builder
        needs to know where the file is to fix it. Looked at, in this order:
          - the module's own file that could not be read (files.status='error'), or one whose name differs only by
            spaces or was longer than 16 characters (the game cuts a resource name at 16);
          - the toolset's working folder <modules>/temp0 when it holds THIS module (same Mod_Name): the toolset works
            there and writes the .mod only on Save, so a blueprint made since the last save is only there. When that
            folder is newer than the .mod, a toolset_unsaved warning is recorded as well;
          - <user>/development (the game loads it, but players don't have it);
          - haks in the hak folders that module.ifo does NOT list (only their key tables are read).
        Read-only: lists folders and reads ERF key tables and one module.ifo; never raises (a place that can't be
        read is skipped)."""
        missing = sorted(nd["name"] for nd in self.nodes.values()
                         if nd["type"] == "blueprint" and not nd["in_module"])
        # scripts, includes and conversations something names but no loaded source holds get the same search (three
        # reports of "these ARE in the module" for an include, a script and 73 conversations): a script is looked
        # for as source and compiled, a conversation as .dlg. The game's own are left out (never "missing").
        for nd in self.nodes.values():
            if nd["in_module"] or not nd["name"] or not n.safe_resref(nd["name"]):
                continue
            if nd["type"] == "script" and not self.is_base_script(nd["name"]):
                missing += [nd["name"] + ".nss", nd["name"] + ".ncs"]
            elif nd["type"] == "conversation" and f"{nd['name']}.dlg" not in self.base_names:
                missing.append(nd["name"] + ".dlg")
        missing = sorted(set(missing))
        if not missing:
            return
        want = set(missing)
        found = defaultdict(list)
        meta = dict(self.db.execute("SELECT key, value FROM meta").fetchall())

        # 1. the module itself: a file that could not be read, or a near-identical name
        try:
            for rr, ext, err in self.db.execute(
                    "SELECT f.resref, f.ext, f.error FROM files f JOIN sources s ON s.id=f.source_id "
                    "WHERE s.kind='module' AND f.status='error'"):
                if f"{rr}.{ext}" in want:
                    found[f"{rr}.{ext}"].append(f"the module has it but it could not be read ({err})")
        except sqlite3.Error:
            pass
        squeezed = defaultdict(list)
        for key in self.resources:
            r, _, e = key.rpartition(".")
            if e in BLUEPRINT_EXTS or e in ("nss", "ncs", "dlg"):
                squeezed[(re.sub(r"\s+", "", r)[:16], e)].append(key)
        for name in missing:
            r, _, e = name.rpartition(".")
            for key in squeezed.get((re.sub(r"\s+", "", r)[:16], e), []):
                if key != name:
                    found[name].append(f"a loaded file is named '{key}' - almost the same name")

        mod_path = meta.get("module_path") or ""
        nwn_user = meta.get("nwn_user") or ""
        nwn_root = meta.get("nwn_root") or ""

        def names_in_folder(folder):
            """Lower-case file names in folder (empty when it can't be listed)."""
            try:
                return {fn.lower(): fn for fn in os.listdir(folder)}
            except OSError:
                return {}

        # 2. the toolset's working copy of this module (only beside a packed .mod; a module folder IS the working copy)
        if os.path.isfile(mod_path):
            mods_dir = os.path.dirname(mod_path)
            temp = next((os.path.join(mods_dir, fn) for low, fn in names_in_folder(mods_dir).items()
                         if low == "temp0" and os.path.isdir(os.path.join(mods_dir, fn))), None)
            listing = names_in_folder(temp) if temp else {}
            same = False
            if "module.ifo" in listing:
                try:
                    with open(os.path.join(temp, listing["module.ifo"]), "rb") as fh:
                        ifo = n.read_gff(fh.read())
                    same = self.text(ifo.get("Mod_Name")) == (meta.get("module_name") or "")
                except Exception:  # noqa - an unreadable working copy is simply not used
                    same = False
            if same:
                for name in missing:
                    if name in listing:
                        found[name].append("the toolset's working folder temp0 (not saved into the .mod yet)")
                try:
                    newest = max(os.path.getmtime(os.path.join(temp, fn)) for fn in listing.values())
                    if newest > os.path.getmtime(mod_path) + 60:
                        self.issue("warning", "toolset_unsaved", "module",
                                   f"The toolset's working folder ({n.shown_name(temp)}) holds this module and has files newer than "
                                   f"{os.path.basename(mod_path)}: it was changed in the toolset and not saved. This "
                                   "analysis read the saved .mod, so recent work is not in it")
                except (OSError, ValueError):
                    pass

            # 2b. another module file beside this one that has the file: a copy saved under another name (a backup, a
            # "- Copy", a new version) is the usual way an analysis ends up reading the wrong file. Only files whose
            # name starts like this module's are looked at, newest first, key tables only (n.erf_names: no link is
            # followed, a damaged or absurdly large table is passed over), until OTHER_MODS_MAX of them were read.
            stem = re.sub(r"[\W_]+", "", os.path.splitext(os.path.basename(mod_path))[0].lower())[:8]
            this = os.path.normcase(os.path.abspath(mod_path))
            cands = []
            for low, fn in names_in_folder(mods_dir).items():
                p = os.path.join(mods_dir, fn)
                if (stem and low.endswith((".mod", ".backupmod")) and re.sub(r"[\W_]+", "", low).startswith(stem)
                        and os.path.normcase(os.path.abspath(p)) != this):
                    try:
                        cands.append((-os.path.getmtime(p), fn, p))
                    except OSError:
                        continue
            read = 0
            for _t, fn, p in sorted(cands):
                if read >= self.OTHER_MODS_MAX:
                    break
                names = n.erf_names(p)
                if names is None:
                    continue
                read += 1
                for name in want & names:
                    found[name].append(f"another module file in the same folder, '{n.shown_name(fn)}' - is that "
                                       "the one open in the toolset?")

        # 3. the development folder: the game loads it before everything else, but only on this machine
        if nwn_user:
            dev = names_in_folder(os.path.join(nwn_user, "development"))
            for name in missing:
                if name in dev:
                    found[name].append("the development folder (only on this computer - players don't have it)")

        # 4. haks that are in the hak folders but not listed in module.ifo. Only the folders this run's settings point
        # at (the user's and install's hak folder, an nwn.ini [Alias] HAK= of the user folder, and where the loaded haks
        # are) - not the guessed Documents folders default_hak_dirs adds, so a test or a second install isn't read.
        loaded_paths = json.loads(meta.get("haks") or "[]")
        loaded = {os.path.normcase(os.path.abspath(h)) for h in loaded_paths}
        dirs = [os.path.dirname(os.path.abspath(h)) for h in loaded_paths]
        for base in (nwn_user, nwn_root):
            if base:
                dirs += [ini_aliases(base).get("HAK"), os.path.join(base, "hak")]
        seen = set()
        for d in dict.fromkeys(x for x in dirs if x):
            for low, fn in sorted(names_in_folder(d).items()):
                p = os.path.normcase(os.path.abspath(os.path.join(d, fn)))
                if not low.endswith(".hak") or p in loaded or p in seen:
                    continue
                seen.add(p)
                try:
                    # a OneDrive / cloud placeholder (offline or recall-on-access, Windows file attributes 0x1000 /
                    # 0x400000) would be downloaded just to read its table: skip it
                    if getattr(os.stat(os.path.join(d, fn)), "st_file_attributes", 0) & 0x401000:
                        continue
                except OSError:
                    continue
                # key table only, no link followed, a damaged or absurdly large table passed over (n.erf_names)
                for name in want & (n.erf_names(os.path.join(d, fn)) or set()):
                    found[name].append(f"hak '{n.shown_name(fn)}', which module.ifo does not list")
        self.db.execute("INSERT OR REPLACE INTO meta VALUES ('found_elsewhere', ?)",
                        (json.dumps({k: v[:4] for k, v in found.items()}),))

    def validate(self):
        """Structural checks that need no compiler.

        Records issues for: #include cycles, .ncs without .nss, scripts with main()/StartingConditional() but no
        .ncs, libraries nothing includes, missing includes and missing scripts (unless base game), and a script
        used in the wrong role (a condition without StartingConditional, an event/action without main)."""
        self.follow_base_includes()
        inc = defaultdict(set)
        inc_line = {}                       # (src, dst) -> the first #include line in src that names dst
        for src, dst, k, v in self.edges:
            if k == "include":
                inc[src].add(dst)
                m_ = re.match(r"line (\d+)", v or "")
                if m_:
                    inc_line[(src, dst)] = min(inc_line.get((src, dst), 1 << 30), int(m_.group(1)))
        seen_cycles = set()
        groups = self._include_groups(inc)           # every loop lies inside one group; judged once per group
        verdict = {}
        # depth-first search with an explicit stack (no recursion limit on deep include chains); a step to a
        # script already on the current path closes a cycle. Each cycle is reported once (keyed by its members).
        # A script whose includes were all explored (done) is not walked again: walking every path made a dense
        # include graph exponential (26 libraries each including all below it: 18 s, 350 never finished - an
        # adversarial probe); every cycle still closes on some step, so each is still found.
        done = set()
        for start in sorted(inc):
            if start in done:
                continue
            stack, path = [(start, iter(sorted(inc[start])))], [start]
            onpath = {start}
            while stack:
                node, it = stack[-1]
                nxt = next(it, None)
                if nxt is None:
                    stack.pop(); done.add(path[-1]); onpath.discard(path.pop()); continue
                if nxt in onpath:
                    cyc = path[path.index(nxt):]
                    key = frozenset(cyc)
                    if key not in seen_cycles and any(c[7:] not in getattr(self, "base_read_ok", ()) for c in cyc):
                        # (a loop among the game's own includes alone is the game's, not the module's)
                        seen_cycles.add(key)
                        # reported on its alphabetically first member, written from there round, so the same cycle
                        # reads the same whatever the walk order (the build audit also compares cycles by members)
                        k0 = cyc.index(min(cyc))
                        cyc = cyc[k0:] + cyc[:k0]
                        cyc.append(cyc[0])
                        grp = groups.get(cyc[0], frozenset(cyc))
                        if grp not in verdict:
                            verdict[grp] = self._group_compiles(grp, inc, inc_line)
                        if verdict[grp]:
                            self.issue("info", "include_cycle", cyc[0],
                                       "#include cycle: " + " -> ".join(c[7:] for c in cyc) +
                                       " (compiles: each file has code before the #include that closes the loop, so "
                                       "the compiler skips a file it has already started)")
                        else:
                            self.issue("error", "include_cycle", cyc[0],
                                       "#include cycle: " + " -> ".join(c[7:] for c in cyc) +
                                       " (the compiler fails: INCLUDE RECURSIVE - a file in the loop has no code "
                                       "before the #include that re-enters it)")
                elif nxt in inc and nxt not in onpath and nxt not in done:
                    stack.append((nxt, iter(sorted(inc[nxt])))); path.append(nxt); onpath.add(nxt)
        scripts = {r[0]: (r[1], r[2], r[3]) for r in
                   self.db.execute("SELECT name, has_main, has_sc, has_ncs FROM scripts")}
        # an area is its .are (size, tiles, events) plus .git (objects) and .gic (comments): a .git or .gic whose .are
        # is gone is left over from a deleted area - the toolset and game can't load it as an area
        are = {k[:-4] for k in self.resources if k.endswith(".are")}
        for nm in sorted({k[:-4] for k in self.resources if k.endswith((".git", ".gic"))} - are):
            parts = [x for x in ("git", "gic") if f"{nm}.{x}" in self.resources]
            self.issue("warning", "area_without_are", f"area:{nm}",
                       f"{' and '.join(nm + '.' + x for x in parts)} but no {nm}.are - left over from a deleted area; "
                       "the game and toolset can't load it")
        ncs_only = {k[:-4] for k in self.resources if k.endswith(".ncs")} - set(scripts)
        for s in sorted(ncs_only):
            self.issue("warning", "compiled_without_source", f"script:{s}",
                       "Compiled .ncs has no .nss source in the module - cannot be reviewed or rebuilt")
        includes_used = {dst for src, dst, k, v in self.edges if k == "include"}
        # a nasher project keeps sources only: nasher compiles them when it packs, and so does a build of this analysis
        # (with the compiler set) - so a missing .ncs is expected there, and noted once instead of per script
        row = self.db.execute("SELECT value FROM meta WHERE key='module_format'").fetchone()
        nasher = bool(row and row[0] == "nasher json")
        uncompiled = [nm for nm, (hm, hs, hn) in scripts.items() if (hm or hs) and not hn]
        # (a plain folder of sources with nothing compiled is grouped later: nwn_analysis.group_not_compiled)
        if nasher and uncompiled:
            self.issue("info", "nasher_not_compiled", "module",
                       f"nasher project: {len(uncompiled)} script(s) are kept as source only (.nss) - nasher compiles them "
                       "when it packs the module, and Build & audit compiles them when the official compiler is set in "
                       "Settings")
        for name, (has_main, has_sc, has_ncs) in scripts.items():
            if (has_main or has_sc) and not has_ncs and not nasher:
                self.issue("warning", "not_compiled", f"script:{name}",
                           "Source has main()/StartingConditional() but no .ncs - will not run until compiled")
            if not has_main and not has_sc and f"script:{name}" not in includes_used:
                self.issue("info", "orphan_library", f"script:{name}",
                           "No main()/StartingConditional() and not #included by anything")
        for src, dst, kind, via in self.edges:
            if not dst.startswith("script:"):
                continue
            name = dst[7:]
            info = scripts.get(name)
            in_mod = info is not None or name in ncs_only
            if kind == "include" and info is None:
                if "(the game's " in via:
                    continue    # an #include line of the game's own include (follow_base_includes): not the module's
                if name in getattr(self, "base_read_ok", ()):
                    # the game's own include, read from its data: nothing to say (a note here read as "the toolkit
                    # can't find the base files" - a tester, 2026-11-10); unread (no game data, a damaged BIF, only a
                    # .ncs in the game) it stays a note below
                    continue
                sev = "info" if self.is_base_script(name) else "error"
                self.issue(sev, "missing_include", src,
                           f"#include \"{name}\" not found in module ({via})" +
                           (" - probably base game" if sev == "info" else ""))
            elif kind in ("event_script", "module_event", "dlg_script", "execute_script", "tag_based_script"):
                if not in_mod:
                    if self.is_base_script(name):
                        continue  # base-game script; reported in missing_refs as 'base game'
                    self.issue("error", "missing_script", src, f"{via} -> '{name}' not found in module")
                    continue
                if info is None:
                    continue
                has_main, has_sc, _ = info
                # in a .dlg, a link's Active field is its condition (needs StartingConditional); Script is the action
                if kind == "dlg_script" and via.endswith("/Active") and not has_sc:
                    self.issue("error", "wrong_script_type", src,
                               f"{via} -> '{name}' is used as a condition but has no StartingConditional()")
                # A condition script (StartingConditional) in an action or event slot works: the engine runs it and
                # ignores the value it returns - builders do this on purpose (a tester's report, 1.5.2), so it is only
                # an info note. A script with neither entry point is an include library: nothing runs - an error.
                elif kind in ("event_script", "module_event", "execute_script") and not has_main:
                    if has_sc:
                        self.issue("info", "wrong_script_type", src,
                                   f"{via} -> '{name}' is a condition script (StartingConditional) used as an "
                                   "event/action script - it runs, and what it returns is ignored")
                    else:
                        self.issue("error", "wrong_script_type", src,
                                   f"{via} -> '{name}' is used as an event/action script but has no main()")
                elif kind == "dlg_script" and via.endswith("/Script") and not has_main:
                    if has_sc:
                        self.issue("info", "wrong_script_type", src,
                                   f"{via} -> '{name}' is a condition script (StartingConditional) used as a "
                                   "conversation action - it runs, and what it returns is ignored")
                    else:
                        self.issue("error", "wrong_script_type", src,
                                   f"{via} -> '{name}' is used as a conversation action but has no main()")


def find_haks(hak_names, explicit=(), search_dirs=()):
    """Locate the module's haks by name. Returns (found paths, missing names).

    hak_names: names from module.ifo (lower case, no extension), in module.ifo order; found keeps that order.
    explicit: hak paths given by the user - an exact name match first, then a loose one (one name is the other
    plus a suffix or prefix at a word boundary, e.g. hak_a and hak_a_v2) when exactly one explicit hak fits and
    that hak is not itself named in module.ifo. search_dirs: folders searched for <name>.hak, case-insensitively.
    Read-only (lists folders)."""
    found, missing = [], []
    exp = {os.path.splitext(os.path.basename(os.path.normpath(h)))[0].lower(): h for h in explicit}
    names = set(hak_names)

    def word_match(a, b):
        """Is `a` found whole inside `b` (not as part of a longer word, so 'core' is not in 'mycore_extras')?"""
        return re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])", b) is not None
    for h in hak_names:
        if h in exp:
            found.append(exp[h]); continue
        loose = [k for k in exp if k not in names and (word_match(h, k) or word_match(k, h))]
        if len(loose) == 1:
            found.append(exp[loose[0]]); continue
        hit = None
        for d in search_dirs:
            if d and os.path.isdir(d):
                for fn in os.listdir(d):
                    if fn.lower() == f"{h}.hak":
                        hit = os.path.join(d, fn); break
            if hit:
                break
        (found.append(hit) if hit else missing.append(h))
    return found, missing


def _nwn_folders(nwn_root=None, nwn_user=None):
    """The folders that may hold the game's hak/, tlk/, modules/ folders and an nwn.ini, in search order: the user
    folder, the install folder, then the usual "Neverwinter Nights" user folders on Windows and macOS
    (Documents/Neverwinter Nights, also under OneDrive) and Linux (~/.local/share). Folders may not exist."""
    home = os.path.expanduser("~")
    return [p for p in (nwn_user, nwn_root, os.path.join(home, "Documents", "Neverwinter Nights"),
                        os.path.join(home, "OneDrive", "Documents", "Neverwinter Nights"),
                        os.path.join(home, ".local", "share", "Neverwinter Nights")) if p]


def ini_aliases(folder):
    """The [Alias] folders of <folder>/nwn.ini as {"HAK": path, "TLK": path, "MODULES": path, ...} (upper-case keys).

    nwn.ini's [Alias] section can move the game's folders (HAK=D:\\NeverwinterNights\\NWN\\hak); a tester kept his
    haks and tlk in the pre-EE layout and the toolkit found none of them (1.5.1). A relative path is taken from the
    folder that holds nwn.ini; backslashes become the system's separator. Read-only; never raises ({} when there is
    no readable nwn.ini or no [Alias] section)."""
    out = {}
    try:
        with open(os.path.join(folder, "nwn.ini"), encoding="latin-1") as f:
            text = f.read()
    except (OSError, TypeError):
        return out
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if section != "alias" or "=" not in line or line.startswith((";", "#")):
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip('"')
        if not val:
            continue
        val = val.replace("\\", os.sep).replace("/", os.sep)
        if not os.path.isabs(val) and not re.match(r"^[A-Za-z]:", val):
            val = os.path.normpath(os.path.join(folder, val))
        out[key.strip().upper()] = val
    return out


INSTALL_DIRS = {"hak": "hk", "tlk": "tlk"}   # <install>/data/<folder>: the haks and talk tables the game ships


def default_dirs(kind, nwn_root=None, nwn_user=None):
    """The folders the game may use for one kind ("hak", "tlk", "modules"), in search order: for each NWN folder
    (_nwn_folders), the folder its nwn.ini [Alias] names for that kind first, then <folder>/<kind>; last the install's
    data/hk or data/tlk (INSTALL_DIRS). Duplicates are dropped; folders may not exist."""
    out = []
    for p in _nwn_folders(nwn_root, nwn_user):
        for d in (ini_aliases(p).get(kind.upper()), os.path.join(p, kind)):
            if d and d not in out:
                out.append(d)
    # the install's own folders for the content the game ships: the premium modules (Kingmaker, ShadowGuard, Witch's
    # Wake...) list km_resources.hak and the like, which the game keeps in <install>/data/hk, and their talk tables
    # in data/tlk - their haks were "not found" (found trying the toolkit on them). Never a modules folder: the
    # Modules-folder housekeeping must not offer to tidy the game's own data
    sub = INSTALL_DIRS.get(kind)
    if nwn_root and sub:
        d = os.path.join(nwn_root, "data", sub)
        if d not in out:
            out.append(d)
    return out


def default_hak_dirs(nwn_root=None, nwn_user=None):
    """The hak folders the game may use, in search order (default_dirs("hak"): nwn.ini [Alias] HAK= folders included)."""
    return default_dirs("hak", nwn_root, nwn_user)


def module_stamp(module_path):
    """How a packed module file looks right now: dict(path, mtime, mtime_ns, size), or {} for a module folder, no
    path, or a file that can't be read. Stored at analysis time (meta module_stamp) and compared later
    (module_changed). mtime is whole seconds (for showing), mtime_ns the exact time (for comparing: a file saved
    again within the same second with the same size is still seen). Never raises."""
    try:
        if module_path and os.path.isfile(module_path):
            st = os.stat(module_path)
            return dict(path=os.path.abspath(module_path), mtime=int(st.st_mtime), mtime_ns=st.st_mtime_ns,
                        size=st.st_size)
    except (OSError, TypeError, ValueError):
        pass
    return {}


def _same_time(a, b):
    """Do two module stamps show the same saved time? The exact time (mtime_ns) decides when both have one with a
    fraction of a second; when either has none (an older stamp, a file restored from a zip or kept on a disk that
    stores whole seconds) the whole second decides - or a restored file would read as "saved again"."""
    na, nb = a.get("mtime_ns"), b.get("mtime_ns")
    if isinstance(na, int) and isinstance(nb, int) and na % 10 ** 9 and nb % 10 ** 9:
        return na == nb
    sa = a.get("mtime") if isinstance(a.get("mtime"), int) else (na // 10 ** 9 if isinstance(na, int) else None)
    sb = b.get("mtime") if isinstance(b.get("mtime"), int) else (nb // 10 ** 9 if isinstance(nb, int) else None)
    return sa == sb


def module_changed(stamp):
    """Has the module file been saved again (or gone) since an analysis read it? stamp: that analysis' module_stamp.
    Returns dict(path, read_saved, now_saved, changed, gone) with times as "YYYY-MM-DD HH:MM" text ("" when a time
    can't be shown), or None when the analysis has no usable stamp (a module folder, made by an older toolkit, or a
    damaged report). Judged by the file's size and time - a file replaced by one of the same size AND time is not
    seen. Reads only the file's size and time; never raises."""
    try:
        if not isinstance(stamp, dict) or not isinstance(stamp.get("path"), str) or not stamp["path"]:
            return None

        def fmt(t):
            try:
                return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(t)))
            except (TypeError, ValueError, OverflowError, OSError):
                return ""
        out = dict(path=stamp["path"], read_saved=fmt(stamp.get("mtime")), now_saved="", changed=False, gone=False)
        now = module_stamp(stamp["path"])
        if not now:
            out["gone"] = True
        else:
            out["now_saved"] = fmt(now["mtime"])
            out["changed"] = now["size"] != stamp.get("size") or not _same_time(stamp, now)
        return out
    except Exception:  # noqa - a notice on the Overview must never take the page down
        return None


def base_tlk_candidates(nwn_root):
    """Where dialog.tlk may be in an install, tried in order: lang/en/data/ (EE, English), then data/ and the
    install root (other layouts). Empty list without nwn_root."""
    return [os.path.join(nwn_root, "lang", "en", "data", "dialog.tlk"), os.path.join(nwn_root, "data", "dialog.tlk"),
            os.path.join(nwn_root, "dialog.tlk")] if nwn_root else []


def locate_custom_tlk(custom_name, nwn_root=None, nwn_user=None):
    """Path of the module's custom tlk in the NWN tlk folders, or None (does not read the file)."""
    if not custom_name:
        return None
    for td in default_dirs("tlk", nwn_root, nwn_user):     # nwn.ini [Alias] TLK= folders included
        if os.path.isdir(td):
            for fn in os.listdir(td):
                if fn.lower() == f"{custom_name.lower()}.tlk":
                    return os.path.join(td, fn)
    return None


TLK_INSIDE = "tlk_from_module"   # <analysis>/: a copy of a custom tlk found only inside the module or a hak


def custom_tlk_inside(custom_name, module_path, hak_paths=()):
    """A custom tlk packed inside the module's haks or the module itself, as (where, bytes), or None.

    Some builders pack <Mod_CustomTlk>.tlk into the .mod or a hak so it travels with the module. The tlk folder is
    where the game is documented to read it (nwn.wiki "TLK": a tlk in a hak "won't be recognized"), so the caller
    reports where the copy was found and asks for a check in game. Searched in load order (nwnlib.source_rank):
    haks in module.ifo order, then the module (a folder or a .mod). where: "hak:<name>" or "module". Read-only;
    never raises (an unreadable hak or module is skipped - the index reports it when it reads that source)."""
    if not custom_name:
        return None
    want = f"{custom_name.lower()}.tlk"
    for kind, path in [("hak", h) for h in hak_paths] + [("module", module_path)]:
        if not path:
            continue
        try:
            if os.path.isdir(path):
                # the same walk the index uses (subfolders too, hidden folders and links skipped), so the quick scan,
                # the index and this search agree on what the module folder holds; the first match in walk order
                for full, _rel in n.walk_folder(path):
                    if os.path.basename(full).lower() == want and os.path.isfile(full):
                        with open(full, "rb") as fh:
                            return "module" if kind == "module" else f"hak:{os.path.basename(path)}", fh.read()
                continue
            erf = n.Erf(path)
            try:
                e = next((e for e in erf.entries if e.filename == want), None)
                if e:
                    label = "module" if kind == "module" else \
                        "hak:" + os.path.splitext(os.path.basename(path))[0].lower()
                    return label, erf.read(e)
            finally:
                erf.close()      # an open handle would lock the .mod/.hak on Windows
        except Exception:  # noqa - best effort: the source itself is read (and any damage reported) by the index
            continue
    return None


def find_tlks(custom_name, explicit=None, nwn_root=None, nwn_user=None, module_path=None, hak_paths=(), out=None):
    """Locate dialog.tlk (base) and the module's custom tlk. Returns (TlkSet, info dict).

    custom_name: Mod_CustomTlk from module.ifo (no extension). explicit: a custom .tlk path given by the user,
    used instead of searching. module_path / hak_paths / out: when the custom tlk is in no tlk folder, it is looked
    for inside the haks and the module (custom_tlk_inside); a copy found there is written to <out>/tlk_from_module/
    (the module and haks are only read) and used, and info custom_inside names where it was ("module" or
    "hak:<name>"). info: base / custom (paths or None), custom_name, custom_inside, custom_missing (True when the
    module names a custom tlk that was found nowhere, or found damaged), custom_damaged (that file's path). A base
    candidate that is not a TLK file is skipped; a damaged custom file is reported, never raised. Writes only inside
    `out`."""
    info = dict(base=None, custom=None, custom_name=custom_name or "", custom_missing=False, custom_inside="",
                custom_damaged="")
    base = None
    for cand in base_tlk_candidates(nwn_root):
        if os.path.isfile(cand):
            try:
                base = n.Tlk(cand); info["base"] = cand; break
            except ValueError:
                pass
    custom = None
    if explicit and os.path.basename(os.path.dirname(os.path.abspath(explicit))) == TLK_INSIDE:
        explicit = None      # an earlier run's copy of a packed tlk (Analyse again passes meta 'tlk'): search afresh,
        #                      so a tlk since moved to the tlk folder, changed or removed from the module is seen
    if explicit and os.path.isfile(explicit):
        try:
            custom = n.Tlk(explicit); info["custom"] = explicit
        except ValueError:
            info["custom_missing"] = True; info["custom_damaged"] = explicit
    elif custom_name:
        p = locate_custom_tlk(custom_name, nwn_root, nwn_user)
        inside = None if p else custom_tlk_inside(custom_name, module_path, hak_paths)
        if p:
            try:
                custom = n.Tlk(p); info["custom"] = p
            except ValueError:
                # cut off or not a talk table at all: a finding (tlk_not_found says so), never a crash of the run
                info["custom_missing"] = True; info["custom_damaged"] = p
        elif inside and out and inside[1][:4] == b"TLK ":
            # n.Tlk reads from a path: keep a copy in the analysis folder (a temp name, then a rename, so a
            # half-written copy is never read). The name is made safe: only the module's own tlk name, lower case.
            d = os.path.join(out, TLK_INSIDE)
            os.makedirs(d, exist_ok=True)
            safe = re.sub(r"[^a-z0-9_\-]", "_", custom_name.lower())[:64] or "custom"
            p = os.path.join(d, f"{safe}.tlk")
            tmp = f"{p}.{os.getpid()}.{time.monotonic_ns()}.tmp"
            try:
                with open(tmp, "wb") as fh:
                    fh.write(inside[1])
                os.replace(tmp, p)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            try:
                custom = n.Tlk(p); info["custom"] = p; info["custom_inside"] = inside[0]
            except ValueError:
                # "TLK " at the start but cut off (a truncated upload): reported as a copy that is not a talk table,
                # never a crash of the whole analysis; the copy is not kept
                os.remove(p)
                info["custom_missing"] = True; info["custom_inside"] = inside[0]
        else:
            info["custom_missing"] = True
            if inside:
                info["custom_inside"] = inside[0]     # found, but not a TLK file (or nowhere to keep a copy)
    return n.TlkSet(base, custom), info


def default_overrides(nwn_user):
    """[<user>/override] when that folder has files, else []. The game loads it after the haks and the module (they
    win over it, see nwnlib.source_rank), so the index reads it to know what a builder's own game shows."""
    if not nwn_user:
        return []
    d = os.path.join(nwn_user, "override")
    return [d] if os.path.isdir(d) and any(True for _ in os.scandir(d)) else []


EXTRA_OVERRIDES = "extra_overrides.json"   # <analysis>/: the extra override folders this analysis reads (your work)


def load_extra_overrides(analysis):
    """The extra override folders saved for an analysis ([] when none, or the file can't be read). Never raises."""
    try:
        with open(os.path.join(analysis, EXTRA_OVERRIDES), encoding="utf-8") as fh:
            v = json.load(fh)
        return [str(x) for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def save_extra_overrides(analysis, folders):
    """Save the extra override folders of an analysis (through a .tmp file); an empty list removes the file.
    Writes only <analysis>/extra_overrides.json. Returns the list saved."""
    folders = [str(f).strip() for f in folders if str(f).strip()]
    p = os.path.join(analysis, EXTRA_OVERRIDES)
    if not folders:
        if os.path.exists(p):
            os.remove(p)
        return []
    os.makedirs(analysis, exist_ok=True)
    tmp = f"{p}.{os.getpid()}.{time.monotonic_ns()}.tmp"    # a name of its own: two saves at once never share one
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(folders, fh, indent=1, ensure_ascii=False)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):                           # a failed write leaves nothing behind
            os.remove(tmp)
    return folders


def source_label(kind, path):
    """How a source is named where one file is in several places: "module", "hak:<name>" or "override:<folder>".
    An override folder is named by its folder, with the folder above it when it is just called "override" (a copy
    of a server's, C:\\copies\\live-server\\override, is "override:live-server/override", and the user folder's own is
    "override:Neverwinter Nights/override"), so two override folders can be told apart."""
    if kind == "module":
        return "module"
    p_ = path.rstrip("/\\")
    base = re.sub(r"\.hak$", "", os.path.basename(p_), flags=re.I)
    if kind == "override" and base.lower() == "override":
        base = os.path.basename(os.path.dirname(p_)) + "/" + base
    return f"{kind}:{base}"


def extra_override_folders(extra):
    """(found, missing) of the extra override folders asked for (a copy of a server's override folder ...): found as
    absolute paths, without repeats; missing as given (no such folder)."""
    found, missing = [], []
    for e in extra or ():
        a_ = os.path.abspath(e)
        if not os.path.isdir(a_) or n._is_link(a_):      # a link is never followed (it could point anywhere)
            missing.append(e)
        elif os.path.normcase(a_) not in [os.path.normcase(x) for x in found]:
            found.append(a_)
    return found, missing


def run_index(module_path, haks=(), overrides=None, tlk=None, out=None, write_json=True, verbose=True,
              nwn_root=None, nwn_user=None, time_budget=None, module_format=None, extra_overrides=()):
    """
    Index a module (+haks/overrides) into <out>/index.sqlite.
    time_budget (seconds): stop cleanly when it is spent and write <out>/index.state; calling again with the
    same arguments resumes. Returns out when finished, or None when checkpointed (call again).

    module_path: module folder or .mod. haks: extra hak paths (those named in module.ifo are found by name in
    the NWN hak folders). overrides: override folders; None (the default) = <nwn_user>/override if it has files, [] =
    none (the clean-build audit indexes that way: players don't have the builder's override folder). tlk: custom
    .tlk path. out: analysis folder (default ./nwn_analysis/<module>). nwn_root / nwn_user: game install and user
    folders (base-game names, dialog.tlk, hak and tlk folders). extra_overrides: more override folders, read before
    the user folder's own - typically a copy of the server's override folder, whose loose 2das and scripts the
    server's scripts read (a PW's loot tables...). Like any override they count for what uses what, never for builds
    (players don't have them); recorded in meta extra_overrides, and a folder that isn't there is an issue
    (override_folder_missing). module_format: recorded in meta for a module that
    came from a nasher project ("nasher json" - the audit passes the original's), so scripts kept as source only are
    judged as in the original. Order of work: module.ifo is read first for the
    custom tlk name, then the module, then the haks it lists, then the overrides, then post_process.
    Never writes outside out; a fresh run (no time_budget, or no index.state) replaces out/index.sqlite.
    """
    t0 = time.time()
    overrides = default_overrides(nwn_user) if overrides is None else list(overrides)
    # extra folders first: the game reads one override folder, so of two copies of a file the server's is the one the
    # server's scripts see (nwnlib.source_rank: lower priority number wins among overrides)
    extra_found, extra_missing = extra_override_folders(extra_overrides)
    overrides = extra_found + [o for o in overrides
                               if os.path.normcase(os.path.abspath(o)) not in [os.path.normcase(x) for x in extra_found]]
    mod_name = os.path.splitext(os.path.basename(os.path.normpath(module_path)))[0]
    out = out or os.path.join(os.getcwd(), "nwn_analysis", mod_name)
    state_path = os.path.join(out, "index.state")
    if time_budget and os.path.exists(state_path):
        return _resume_index(module_path, haks, overrides, tlk, out, write_json, verbose, nwn_root, nwn_user,
                             time_budget, state_path, t0)
    if os.path.exists(state_path):
        os.remove(state_path)      # a run without a budget starts fresh: an old checkpoint no longer matches
    # a nasher project (GFF files as JSON text): converted into an ordinary module folder inside `out` first, and that
    # copy is indexed (builds start from it). The project folder is only read. A resumed run keeps using the copy.
    module_source, conv = None, None
    import nwn_nasher
    if nwn_nasher.is_project(module_path):
        module_source = os.path.abspath(module_path)
        os.makedirs(out, exist_ok=True)
        conv = nwn_nasher.convert(module_path, os.path.join(out, nwn_nasher.CONVERTED))
        module_path = conv["dest"]
        write_json = False      # the project already holds every GFF file as JSON: no second copy in out/json
    # peek at module.ifo for the custom tlk name so names resolve during indexing
    # (best effort: a damaged module.ifo is reported later, when the module itself is indexed)
    custom_name = ""
    try:
        if os.path.isdir(module_path):
            ifo = os.path.join(module_path, "module.ifo")
            root_ = n.read_gff_file(ifo) if os.path.isfile(ifo) else None
        else:
            erf_ = n.Erf(module_path)
            try:
                e_ = next((e for e in erf_.entries if e.filename == "module.ifo"), None)
                root_ = n.read_gff(erf_.read(e_)) if e_ else None
            finally:
                erf_.close()      # add_source opens the .mod again; an open handle would lock it on Windows
        custom_name = (root_.get("Mod_CustomTlk") or "") if root_ else ""
    except Exception:  # noqa
        pass
    if nwn_progress.ENABLED or nwn_progress.hooked():
        try:
            import nwn_quickscan
            pl = nwn_quickscan.plan_sources(module_path, haks, overrides, nwn_root, nwn_user)
            nwn_progress.emit(phase="plan", units=round(pl["units"]), files=pl["files"], bytes=pl["bytes"],
                              sources=[dict(name=s_["name"], kind=s_["kind"], files=s_["files"]) for s_ in pl["sources"]])
        except Exception as ex:  # noqa - progress is best-effort, never blocks the run
            ix_note = f"(progress plan unavailable: {ex})"
            print(ix_note, flush=True)
    nwn_progress.emit(phase="index", done_units=0, done_files=0, source="module.ifo")
    tlkset, tlk_info = find_tlks(custom_name, tlk, nwn_root, nwn_user, module_path,
                                 _ifo_hak_paths(root_ if custom_name else None, haks, nwn_root, nwn_user), out)
    ix = Indexer(out, tlkset, write_json, verbose)
    ix.log(f"Indexing '{mod_name}' -> {out}")
    if tlk_info["custom"] or tlk_info["base"]:
        ix.log(f"  tlk: base={tlk_info['base'] or 'none'} custom={tlk_info['custom'] or 'none'}")
    for o in overrides:
        ix.log(f"  override folder: {o}  (the haks and the module win over it, as in the game)")
    _tlk_issues(ix, custom_name, tlk_info)
    ix.tlk_info = tlk_info
    if time_budget:
        ix.budget = (t0 + time_budget, state_path)
    ix.db.execute("INSERT INTO meta VALUES ('module_path', ?)", (os.path.abspath(module_path),))
    ix.db.execute("INSERT INTO meta VALUES ('indexed_at', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
    # which file was read, and how it looked then (a packed .mod only): the Overview shows it and says when the file
    # has been saved again since - a tester's "these files ARE in the module" was unanswerable without it
    ix.db.execute("INSERT INTO meta VALUES ('module_stamp', ?)", (json.dumps(module_stamp(module_path)),))
    ix.db.execute("INSERT INTO meta VALUES ('tlk_custom_name', ?)", (custom_name,))
    ix.db.execute("INSERT INTO meta VALUES ('extra_overrides', ?)", (json.dumps(extra_found),))
    for e in extra_missing:
        ix.issue("warning", "override_folder_missing", "module",
                 f"the extra override folder '{e}' was not found, so it was not read - copy the server's override "
                 "folder to this computer again, or remove it from the list (Overview > Server override folders)")
    if module_format and not conv:
        # the audit's index of a clean build made from a nasher project: judged by the same rules as the original
        ix.db.execute("INSERT INTO meta VALUES ('module_format', ?)", (module_format,))
    if conv:
        ix.db.execute("INSERT INTO meta VALUES ('module_source', ?)", (module_source,))
        ix.db.execute("INSERT INTO meta VALUES ('module_format', 'nasher json')")
        ix.log(f"  nasher project: {module_source} - {conv['converted']} JSON file(s) converted and {conv['copied']} "
               f"copied into {module_path} (the project folder is only read)")
        for e in conv["errors"]:
            ix.issue("error", "json_unreadable", "module", f"{e} - left out of the analysis; fix the file (or run "
                     "nasher pack and analyse the .mod) and analyse again")
        for name, used, ignored in conv["clashes"]:
            ix.issue("warning", "json_duplicate_name", f"file:{name}", f"the project holds {name} twice: {used} was "
                     f"used, {ignored} ignored - a module holds one file per name; remove or rename one of them")
    try:
        ix.add_source(module_path, "module", 0)
    except Checkpoint as cp:
        ix.save_state(state_path, dict(sources=[[module_path, "module", 0, cp.sid]], pos=(0, cp.j), phase="sources"))
        ix.log(f"  checkpoint: module file {cp.j} (run again to continue)")
        ix.db.close()
        return None
    plan = _plan_after_module(ix, haks, overrides, nwn_root, nwn_user, tlk_info)
    return _index_sources(ix, plan, 0, 0, state_path, t0, time_budget, out)


def _module_ifo(module_path):
    """module.ifo of a module folder or .mod as a GFF struct, or None (missing or unreadable). Never raises; the
    index reports a damaged module.ifo when it reads the module itself."""
    try:
        if os.path.isdir(module_path):
            ifo = os.path.join(module_path, "module.ifo")
            return n.read_gff_file(ifo) if os.path.isfile(ifo) else None
        erf_ = n.Erf(module_path)
        try:
            e_ = next((e for e in erf_.entries if e.filename == "module.ifo"), None)
            return n.read_gff(erf_.read(e_)) if e_ else None
        finally:
            erf_.close()      # add_source opens the .mod again; an open handle would lock it on Windows
    except Exception:  # noqa
        return None


def _ifo_hak_paths(root, haks, nwn_root, nwn_user):
    """The hak files module.ifo lists, found as the index finds them (find_haks), in module.ifo order - where a
    custom tlk packed into a hak is looked for. [] when root is None. Never raises; reads folder listings only."""
    if root is None:
        return []
    try:
        names = [h.get("Mod_Hak") for h in (root.get("Mod_HakList", []) or []) if h.get("Mod_Hak")]
        if root.get("Mod_Hak"):      # the older single field naming one hak, added after the list
            names.append(root.get("Mod_Hak"))
        found, _ = find_haks([h.lower() for h in names], haks, default_hak_dirs(nwn_root, nwn_user))
        return found
    except Exception:  # noqa
        return []


def _tlk_issues(ix, custom_name, tlk_info):
    """Issues about the module's custom talk table: not found anywhere (error), found only inside the module or a
    hak (warning - the game is documented to read it from the tlk folder, so it asks for a check in game), or a
    copy there that is not a TLK file (error)."""
    where = tlk_info.get("custom_inside") or ""
    place = "the module" if where == "module" else (f"the hak '{where[4:]}'" if where else "")
    if tlk_info.get("custom_damaged"):
        ix.issue("error", "tlk_not_found", "module", f"the custom talk table {tlk_info['custom_damaged']} is damaged "
                 "or not a talk table (cut off?) - custom names and descriptions cannot be checked; replace it "
                 "with a good copy")
    elif tlk_info.get("custom_missing") and where:
        ix.issue("error", "tlk_not_found", "module", f"module.ifo names custom talk table '{custom_name}.tlk'; it is "
                 f"not in the NWN tlk folder, and the copy inside {place} is damaged or not a talk table - custom names and "
                 "descriptions cannot be checked")
    elif tlk_info.get("custom_missing"):
        ix.issue("error", "tlk_not_found", "module", f"module.ifo names custom talk table '{custom_name}.tlk' but it "
                 "was not found in the NWN tlk folder, the module or its haks - custom names/descriptions cannot be "
                 "checked")
    elif where:
        ix.issue("warning", "tlk_inside_module", "module", f"custom talk table '{custom_name}.tlk' is packed inside "
                 f"{place} and is not in the NWN tlk folder - names were read from that copy. The game is documented "
                 "to read a custom tlk from the tlk folder only, so check in game that custom names show")


def _plan_after_module(ix, haks, overrides, nwn_root, nwn_user, tlk_info):
    """Once the module itself is indexed: find its haks, record the settings in meta, read the base game's resource
    names, and return the plan of the sources still to load. Used by the fresh run and by a resumed run whose
    module was interrupted, so both do exactly the same.

    ix: the Indexer after add_source(module). haks / overrides / nwn_root / nwn_user: as run_index. tlk_info: from
    find_tlks. Returns [[path, kind, priority, source id or None], ...] - haks in module.ifo order, then overrides;
    the source id is filled in once a source is started, and the list is saved with every checkpoint so a resumed
    run continues the same plan."""
    # OR REPLACE / IF NOT EXISTS: a resumed run whose previous step was killed after this had run (but before its
    # state was written) does it again on the same database
    hak_names = [ix.nodes[d]["name"] for s_, d, k, v in ix.edges if k == "hak"]
    found, missing = find_haks(hak_names, haks, default_hak_dirs(nwn_root, nwn_user))
    for h in haks:  # explicitly given haks not listed in module.ifo are still loaded
        if h not in found:
            found.append(h)
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('haks_missing', ?)", (json.dumps(missing),))
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('haks', ?)", (json.dumps([os.path.abspath(h) for h in found]),))
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('nwn_root', ?)", (nwn_root or "",))
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('nwn_user', ?)", (nwn_user or "",))
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('tlk', ?)", (tlk_info.get("custom") or "",))
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('tlk_base', ?)", (tlk_info.get("base") or "",))
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('tlk_inside', ?)", (tlk_info.get("custom_inside") or "",))
    for h in missing:
        ix.issue("error", "hak_not_loaded", f"hak:{h}",
                 f"module.ifo uses hak '{h}.hak' but it was not found/loaded - anything it provides (2das, "
                 "scripts, models) is invisible, so unused-file results are downgraded to Review")
    base = n.base_game_names(nwn_root)
    if not nwn_root:
        # no install folder set and none detected: said on the Issues page too, not only the Overview banner - a
        # tester read "conversation not found" for one of the game's own files and nothing there told him why
        ix.issue("warning", "base_game_not_found", "module",
                 "no NWN install folder is set and none was found, so the base game was not read - the game's own "
                 "scripts, conversations, blueprints and textures can't be told apart from missing ones, and some "
                 "\"not found\" findings below are the game's files. Set the install folder (the one containing "
                 "'data') in Settings and analyse again")
    elif not base:
        ix.issue("warning", "base_game_not_found", "module",
                 f"the NWN install folder '{nwn_root}' has no data/*.key files, so the base game was not read - "
                 "base-game scripts, blueprints and textures can't be told apart from missing ones. Set the install "
                 "folder (the one containing 'data') in Settings and re-analyse")
    ix.db.execute("CREATE TABLE IF NOT EXISTS base_resources(name TEXT PRIMARY KEY)")
    ix.db.executemany("INSERT OR IGNORE INTO base_resources VALUES (?)", ((b,) for b in base))
    ix.db.execute("INSERT OR REPLACE INTO meta VALUES ('base_index', ?)", (str(len(base)),))
    ix.base_names = base
    return [[h, "hak", i + 1, None] for i, h in enumerate(found)] + \
           [[o, "override", 100 + i, None] for i, o in enumerate(overrides)]


def _index_sources(ix, plan, si, j, state_path, t0, time_budget, out):
    """Load every source in plan from (si, j); checkpoint when the budget runs out.

    si: index in plan of the source to start with; j: item to start at within that source. After the last
    source, post_process runs (unless less than 20 s of the budget is left: then a "post" checkpoint is saved).
    Returns out when the index is complete (index.state removed), None after a checkpoint."""
    for k in range(si, len(plan)):
        path, kind, prio, sid = plan[k]
        try:
            plan[k][3] = ix.add_source(path, kind, prio, start=j if k == si else 0, sid=sid)
        except Checkpoint as cp:
            plan[k][3] = cp.sid
            ix.save_state(state_path, dict(sources=plan, pos=(k, cp.j), phase="sources"))
            ix.log(f"  checkpoint: source {k + 1}/{len(plan)} file {cp.j} (run again to continue)")
            ix.db.close()
            return None
    if time_budget and time.time() > ix.budget[0] - 20:
        # not enough time left for post-processing in this chunk: save and let the next call do it
        ix.save_state(state_path, dict(sources=plan, pos=(len(plan), 0), phase="post"))
        ix.log("  checkpoint: all sources loaded; post-processing on the next run")
        ix.db.close()
        return None
    ix.budget = None
    nwn_progress.emit(phase="post", stage="Linking everything together")
    ix.post_process()
    ix.log(f"  files: {sum(ix.stats.values())}  nodes: {len(ix.nodes)}  edges: {len(ix.edges)}  "
           f"issues: {len(ix.issue_rows)}  ({time.time() - t0:.1f}s)")
    ix.db.close()
    if os.path.exists(state_path):
        os.remove(state_path)
    return out


def _resume_index(module_path, haks, overrides, tlk, out, write_json, verbose, nwn_root, nwn_user,
                  time_budget, state_path, t0):
    """Continue a checkpointed run from index.state (arguments as run_index). Returns as _index_sources.

    Three cases: the module itself was interrupted (finish it, then _plan_after_module exactly as the fresh run
    does), a hak/override was interrupted, or only post-processing is left."""
    custom_name = ""
    try:
        db = sqlite3.connect(os.path.join(out, "index.sqlite"))
        custom_name = db.execute("SELECT value FROM meta WHERE key='tlk_custom_name'").fetchone()
        custom_name = custom_name[0] if custom_name else ""
        db.close()
    except Exception:  # noqa
        pass
    tlkset, tlk_info = find_tlks(custom_name, tlk, nwn_root, nwn_user, module_path,
                                 _ifo_hak_paths(_module_ifo(module_path) if custom_name else None, haks, nwn_root,
                                                nwn_user), out)
    ix = Indexer(out, tlkset, write_json, verbose, resume=True)
    progress = ix.load_state(state_path)
    ix.tlk_info = ix.tlk_info or tlk_info
    ix.budget = (t0 + time_budget, state_path)
    ix.log(f"Resuming index of '{os.path.basename(module_path)}' ({progress['phase']}, "
           f"{sum(ix.stats.values())} files so far)")
    plan = progress["sources"]
    si, j = progress["pos"]
    if progress["phase"] == "sources" and si == 0 and plan and plan[0][1] == "module":
        # module itself was interrupted: finish it, then discover haks exactly as the fresh run does
        path, kind, prio, sid = plan[0]
        try:
            ix.add_source(path, kind, prio, start=j, sid=sid)
        except Checkpoint as cp:
            ix.save_state(state_path, dict(sources=plan, pos=(0, cp.j), phase="sources"))
            ix.log(f"  checkpoint: module file {cp.j} (run again to continue)")
            ix.db.close()
            return None
        plan = _plan_after_module(ix, haks, overrides, nwn_root, nwn_user, tlk_info)
        return _index_sources(ix, plan, 0, 0, state_path, t0, time_budget, out)
    if progress["phase"] == "post":
        # time_budget=None: post-processing is not split, so it always runs to the end in this call
        return _index_sources(ix, plan, len(plan), 0, state_path, t0, None, out)
    return _index_sources(ix, plan, si, j, state_path, t0, time_budget, out)


def main(argv=None):
    """Command line: index one module (no time budget). See the module docstring for the arguments."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("module", help="expanded module folder, or a .mod file")
    ap.add_argument("--hak", action="append", default=[], help="hak file or folder (repeatable)")
    ap.add_argument("--override", action="append", default=[], help="override folder (repeatable)")
    ap.add_argument("--tlk", help="dialog.tlk (resolves names stored as talk-table numbers)")
    ap.add_argument("--out", help="output folder (default ./nwn_analysis/<module>)")
    ap.add_argument("--no-json", action="store_true", help="skip writing per-file JSON")
    a = ap.parse_args(argv)
    run_index(a.module, a.hak, a.override or None, a.tlk, a.out, not a.no_json)


if __name__ == "__main__":
    main()
