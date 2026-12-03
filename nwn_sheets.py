"""
nwn_sheets.py - spreadsheet round-trips for the Issues, Safe to delete and Duplicates pages.

Why this exists
---------------
On a large module some decisions are quicker in a spreadsheet: marking 300 issues "accepted - by design", or going
through 2,000 deletion candidates with a colleague. Each page exports a CSV; the builder fills one column and imports
the file again. This module turns such a file into a plan the page shows before anything is saved:
    plan_issues      by_design yes / no per issue (key column)          -> accept / unaccept
    plan_deletions   delete yes / no per artefact (node column)         -> tick / untick on Safe to delete
    plan_merges      merge yes / no per duplicate group (group column)  -> tick / untick on Duplicates
Every row of the file ends up in exactly one place - changed, unchanged (empty cell, or already so) or refused with
its row number and why - and nothing is guessed: rows for one thing that disagree, or a refused row next to a good
one, refuse that thing on every row.

The Safe to delete and Duplicates ticks live in the browser (the page's plan), so for those the page applies the
plan; issues accepted as by design live in <analysis>/accepted_issues.json, written by the dashboard
(apply_issue_plan works out the new contents). CSV reading (encodings, delimiters, row numbers) is nwn_csvio's.

Reads only the data it is given; writes nothing.
"""
from __future__ import annotations

import re

import nwn_csvio

YES = {"yes", "y", "true", "1", "x"}
NO = {"no", "n", "false", "0"}


def issue_key(i):
    """The key an accepted issue is stored under: category|node|label (the Issues page uses the same)."""
    return f"{i['category']}|{i['node']}|{i['label']}"


# A missing include names the library that defines the function ("calls Fn() which is defined in 'lib_a' ..."). Which
# library is named can change without the finding changing - the first of several definers was deleted by a build, or
# a newer toolkit names include libraries before scripts with a main() - so its quoted names are masked in every
# signature (accepted issues, the build audit, the Issues page's issueSig): the finding is "calls Fn()" (second
# adversarial pass on 1.5.11: a Safe deletion of one definer failed the audit and lost the owner's ticks).
_LIB_NAMES = re.compile(r"'[^']*'(?: or '[^']*')*")


def mask_libs(text):
    """text with the quoted library names of a missing-include detail ("calls Fn() ...") replaced by '*'; any other
    text unchanged. Never raises."""
    t = str(text or "")
    return _LIB_NAMES.sub("'*'", t) if t.startswith("calls ") else t


# ". Found elsewhere: ..." (nwn_analysis.add_found_elsewhere, missing blueprints) is always the END of a detail and
# says where a builder may still have the file - on this PC, today. It is not part of what the issue is: a by-design
# tick must still match when a backup copy is deleted, and a build's audit must not call the issue new because the
# clean build's folder has other neighbours (an adversarial pass: a no-op build FAILed on it).
ELSEWHERE_TAIL = re.compile(r"\. Found elsewhere: .*$", re.S)


def without_elsewhere(text):
    """text without its ". Found elsewhere: ..." tail (unchanged when it has none). Never raises."""
    return ELSEWHERE_TAIL.sub("", str(text or ""))


def issue_sig(detail):
    """The issue's detail with every number masked, up to "; used by " when it has one: an accepted issue counts again
    only if its text changes in another way after a re-analysis (the Issues page and nwn_facts use the same rule).
    The list of users is left out so that accepting a missing script covers every object that names it, including
    ones added later (a tester leaves OnConversation names a script that doesn't exist on purpose, on dozens of NPCs).
    A stored signature is cut the same way, so ones saved before this rule still match (sig_matches)."""
    return re.sub(r"\d+", "#", mask_libs(without_elsewhere(detail).split("; used by ")[0]))


def sig_matches(stored, detail):
    """Does an accepted issue's stored signature still match this detail? (older signatures held the whole text)"""
    return mask_libs(without_elsewhere(stored).split("; used by ")[0]) == issue_sig(detail)


# One accepted_issues.json entry per key (category|node|label). One script or object can carry several issues of one
# category under the same key - a script missing two includes has two missing_include issues - so an entry keeps every
# accepted signature in "sigs" ({signature: {note, accepted_at}}). Before 1.5.7 an entry held one signature ("sig"),
# and accepting a second issue of the same key replaced the first, which then came back as "changed since you
# accepted it" (a tester's report). "sig" is still written (the latest) so older toolkits reading the file keep
# working as before.
SIG_MAX = 4000      # characters of a signature that are stored and compared (a very long detail is cut the same way)


def _cut(sig):
    """A stored signature cut at "; used by ", as issue_sig cuts a detail (older signatures held the whole text), and
    to SIG_MAX characters - the length stored - so storing, matching and un-accepting all compare the same text."""
    return mask_libs(str(sig).split("; used by ")[0])[:SIG_MAX]


def sigs_of(entry):
    """{signature: {note, accepted_at}} of every issue accepted under one accepted_issues.json entry; an old entry
    gives its one "sig". Never raises for a damaged entry (it gives {})."""
    if not isinstance(entry, dict):
        return {}
    out = {}
    for k, v in (entry.get("sigs") or {}).items() if isinstance(entry.get("sigs"), dict) else ():
        v = v if isinstance(v, dict) else {}
        out[_cut(k)] = dict(note=v.get("note") or "", accepted_at=v.get("accepted_at"))
    if entry.get("sig") is not None:
        # the top-level sig is the latest accepted (apply_issue_plan writes it so); keep it last in the order, with its
        # own time when "sigs" has one. An entry an older toolkit wrote has only this one.
        top = _cut(entry["sig"])
        old = out.pop(top, None)
        out[top] = old or dict(note=entry.get("note") or "", accepted_at=entry.get("accepted_at"))
    return out


def entry_sigs(entry):
    """{signature: note} of every issue accepted under one accepted_issues.json entry (sigs_of without the times)."""
    return {k: v["note"] for k, v in sigs_of(entry).items()}


def accepted_match(entry, detail):
    """Is the issue with this detail accepted under this entry? Returns its note ("" when it has none), or None."""
    sigs = entry_sigs(entry)
    sg = _cut(issue_sig(detail))
    return sigs[sg] if sg in sigs else None


def all_issues(report, compile_result=None):
    """The issues the Issues page lists: the report's, plus one per official-compiler error when the compiler ran
    (compile.json: {"status": "ran", "results": {script: [error lines]}})."""
    out = list(report.get("issues") or [])
    cr = compile_result or {}
    if cr.get("status") == "ran":
        for sc, errs in (cr.get("results") or {}).items():
            import nwn_compile
            # the compiler's text is the detail (ticks match it); the nesting-limit error gets its fix
            out += [dict(severity="error", category="compile_error", node="script:" + sc, label=sc, detail=e,
                         **({"fix": nwn_compile.DEPTH_FIX} if "TOO MANY LEVELS" in e.upper() else {}))
                    for e in errs]
    return out


def _yes_no(text):
    """'yes' -> True, 'no' -> False, '' -> None; anything else raises ValueError."""
    v = nwn_csvio.uncell(text).lower()
    if not v:
        return None
    if v in YES:
        return True
    if v in NO:
        return False
    raise ValueError(f"'{nwn_csvio.uncell(text)}' is not yes or no")


def _resolve(rows, value_col, find):
    """Shared walk of an import: for each row read value_col (yes/no/empty) and find(row) -> (thing key, thing,
    None) or (None, None, why). Returns (decisions {key: (value, thing, first row)}, refused, unchanged,
    duplicates). A thing whose rows disagree, or that has one refused row, is refused on all its rows."""
    refused, unchanged, per = [], 0, {}
    for r in rows:
        try:
            v = _yes_no(r.get(value_col, ""))
        except ValueError as ex:
            v, bad = None, str(ex)
        else:
            bad = None
        if v is None and not bad:
            unchanged += 1
            continue
        key, thing, why = find(r)
        why = bad or why
        if key is None:
            refused.append(dict(row=r["_row"], item=r.get("_label", ""), why=why))
            continue
        per.setdefault(key, []).append((r["_row"], v, why, thing))
    decisions, dupes = {}, 0
    for key, lst in per.items():
        rows_ = ", ".join(str(x[0]) for x in lst)
        bad = [x for x in lst if x[2]]
        if bad or len({x[1] for x in lst}) > 1:
            for row, _v, why, _t in lst:
                # an issue's decision key is (key, signature): the page shows the key
                refused.append(dict(row=row, item=str(key[0] if isinstance(key, tuple) else key), why=why or (
                    f"rows {rows_} disagree about this one" if not bad else
                    f"another row for this one was refused (rows {rows_})")))
            continue
        dupes += len(lst) - 1
        decisions[key] = (lst[0][1], lst[0][3], lst[0][0])
    refused.sort(key=lambda x: x["row"])
    return decisions, refused, unchanged, dupes


def plan_issues(issues, accepted, data):
    """What importing a by-design spreadsheet would do (a preview; writes nothing).

    issues: all_issues(); accepted: the current accepted_issues.json dict; data: the CSV bytes, with columns key and
    by_design (yes / no / empty), optionally note and detail (detail picks between issues that share a key, e.g. one
    script's compiler errors). Returns dict(rows, accept [{key, sig, category, label, note, row}], unaccept [{key,
    label, row}], unchanged, refused [{row, item, why}], duplicates). Raises ValueError for an unreadable file or a
    missing column."""
    rows = nwn_csvio.read_upload(data, required=("key", "by_design"))
    by_key = {}
    for i in issues:
        by_key.setdefault(issue_key(i), []).append(i)

    def find(r):
        k = nwn_csvio.uncell(r["key"])
        r["_label"] = k
        lst = by_key.get(k)
        if not lst:
            return None, None, "no issue with this key in the analysis (export again: it may have been re-run)"
        det = issue_sig(nwn_csvio.uncell(r.get("detail", "")))
        pick = next((i for i in lst if issue_sig(i["detail"]) == det), None) if det else lst[0]
        if pick is None:
            if len(lst) > 1:     # several issues under this key and the row's detail names none of them: never guess
                return None, None, (f"none of the {len(lst)} issues under this key has this detail any more "
                                    "(export again)")
            pick = lst[0]        # the one issue of the key, its text changed since the export
        # one decision per issue, not per key: two rows of one key with different details are two issues (a script
        # missing two includes), not a repeated row
        return (k, issue_sig(pick["detail"])), (pick, nwn_csvio.uncell(r.get("note", ""))), None
    dec, refused, unchanged, dupes = _resolve(rows, "by_design", find)
    out = dict(rows=len(rows), accept=[], unaccept=[], refused=refused, duplicates=dupes)
    for (k, _sg), (v, (i, note), row) in dec.items():
        cur = accepted.get(k)
        sig = issue_sig(i["detail"])
        have = accepted_match(cur, i["detail"])          # this issue's note when it is accepted, else None
        if v:
            if have is not None and have == (note or have):
                unchanged += 1
            else:
                out["accept"].append(dict(key=k, sig=sig, category=i["category"], label=i["label"],
                                          note=note or have or (cur or {}).get("note", ""), row=row))
        elif have is not None:
            out["unaccept"].append(dict(key=k, sig=sig, label=i["label"], row=row))
        else:
            unchanged += 1
    out["unchanged"] = unchanged
    for k in ("accept", "unaccept"):
        out[k].sort(key=lambda x: x["row"])
    return out


def apply_issue_plan(accepted, plan, now):
    """The accepted_issues.json contents after a plan (text fields length-capped as the single-issue tick does).

    An accept entry adds its signature to the key's entry - others accepted under the same key stay (see sigs_of). An
    unaccept entry with a sig removes just that one, and the key when none is left; without a sig it removes the whole
    key. "sig" / "note" keep the latest one, so an older toolkit reading the file works as it did. now: the time text
    to record. Returns a new dict; the given one is not changed."""
    out = dict(accepted)

    def store(key, base, sigs):
        if not sigs:
            out.pop(key, None)
            return
        last = list(sigs)[-1]
        out[key] = dict(base, sig=last, note=sigs[last]["note"], sigs=sigs)
    for a in plan["accept"]:
        sigs = sigs_of(out.get(a["key"]))
        sg = _cut(a["sig"])
        sigs.pop(sg, None)                               # re-accepting moves it to the end (the latest)
        sigs[sg] = dict(note=str(a.get("note") or "")[:2000], accepted_at=now)
        store(a["key"], dict(category=str(a["category"])[:200], label=str(a["label"])[:500], accepted_at=now), sigs)
    for u in plan["unaccept"]:
        old = out.get(u["key"])
        if old is None:
            continue
        if not isinstance(old, dict):
            old = {}                                     # a hand-damaged entry: un-accepting it just removes it
        sigs = {} if u.get("sig") is None else sigs_of(old)
        sigs.pop(_cut(u.get("sig") or ""), None)
        store(u["key"], {k: v for k, v in old.items() if k not in ("sig", "note", "sigs")}, sigs)
    return out


def plan_deletions(report, data, allow_review):
    """What importing a Safe-to-delete spreadsheet would do: columns node and delete (yes / no / empty). Review
    items can be ticked only when allow_review is on (as on the page). Returns dict(rows, tick [node], untick [node],
    unchanged, refused, duplicates); the page applies tick/untick to its plan. Writes nothing."""
    rows = nwn_csvio.read_upload(data, required=("node", "delete"))
    known = {d["node"]: d for d in report.get("deletions") or []}

    def find(r):
        nd = nwn_csvio.uncell(r["node"])
        r["_label"] = nd
        d = known.get(nd)
        if not d:
            return None, None, "not on the Safe to delete list (it is in use, or the module was analysed again)"
        return nd, d, None
    dec, refused, unchanged, dupes = _resolve(rows, "delete", find)
    out = dict(rows=len(rows), tick=[], untick=[], refused=refused, duplicates=dupes, unchanged=unchanged)
    for nd, (v, d, row) in dec.items():
        if v and d["status"] == "Review" and not allow_review:
            refused.append(dict(row=row, item=nd, why="marked Review - tick 'allow Review items' on Safe to delete "
                                                      "first: " + (d.get("reason") or "")[:200]))
        else:
            out["tick" if v else "untick"].append(nd)
    refused.sort(key=lambda x: x["row"])
    return out


def plan_merges(report, data):
    """What importing a Duplicates spreadsheet would do: columns group and merge (yes / no / empty). Only groups
    the analysis marked mergeable can be ticked. Returns dict(rows, tick [group id], untick [group id], unchanged,
    refused, duplicates); the page applies it. Writes nothing."""
    rows = nwn_csvio.read_upload(data, required=("group", "merge"))
    groups = {g["id"]: g for g in report.get("duplicates") or []}

    def find(r):
        txt = nwn_csvio.uncell(r["group"]).lstrip("#")
        r["_label"] = txt
        if not txt.isdigit():
            return None, None, f"'{txt}' is not a group number"
        g = groups.get(int(txt))
        if not g:
            return None, None, f"no duplicate group #{txt} (the module may have been analysed again)"
        return g["id"], g, None
    dec, refused, unchanged, dupes = _resolve(rows, "merge", find)
    out = dict(rows=len(rows), tick=[], untick=[], refused=refused, duplicates=dupes, unchanged=unchanged)
    for gid, (v, g, row) in dec.items():
        if v and not g.get("mergeable"):
            refused.append(dict(row=row, item=f"#{gid}", why="this group needs a manual decision: " +
                                ("; ".join(g.get("blocked") or []) or "it can't be merged automatically")[:300]))
        else:
            out["tick" if v else "untick"].append(gid)
    refused.sort(key=lambda x: x["row"])
    return out
