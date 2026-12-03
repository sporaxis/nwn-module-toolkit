"""Search boxes: wildcards and the clear button (a tester's two suggestions, 2026-11-07).

Every search box in dashboard.html filters through has() -> searchFn(): plain text is found anywhere; * (any run of
characters) and ? (one character) make a pattern the whole value must match, as in file names. The server's searches
(nwn_dashboard.find_objects / find_files, for big modules) read the text the same way through like_pattern() and SQL
LIKE ... ESCAPE. These checks run the page's own function in Node (skipped without Node) and compare it with SQLite on
the same names, and check that every search box gets a clear button.

Run: python tests/test_search.py   (ends "N/M checks passed")
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _harness as h  # noqa: E402

sys.path.insert(0, h.ROOT)
import nwn_dashboard as D  # noqa: E402

check = h.check

NAMES = ["prc_aura", "x_prc_aura", "airlessaura3", "melody3", "aura3x", "nw_s0_fireball", "nw_s0_firebal", "a.b",
         "axb", "f(x)", "50%off", "50xoff", "back\\slash", "under_score", "underxscore", "[tag]", "PRC_Upper"]
# (search text as typed, the names it must find)
CASES = [
    ("prc", ["prc_aura", "x_prc_aura", "PRC_Upper"]),
    ("prc_*", ["prc_aura", "PRC_Upper"]),
    ("*aura?", ["airlessaura3"]),
    ("*aura*", ["prc_aura", "x_prc_aura", "airlessaura3", "aura3x"]),
    ("nw_s0_firebal?", ["nw_s0_fireball"]),
    ("nw_s0_firebal*", ["nw_s0_fireball", "nw_s0_firebal"]),
    ("a.b", ["a.b"]),                       # a dot is a dot, not "any character"
    ("a?b", ["a.b", "axb"]),
    ("f(x)*", ["f(x)"]),
    ("50%", ["50%off"]),                    # % is plain text, not SQL's wildcard
    ("under_score", ["under_score"]),       # _ is plain text, not SQL's one-character wildcard
    ("back\\slash", ["back\\slash"]),
    ("[tag]", ["[tag]"]),
    ("*e*o*", ["melody3", "under_score", "underxscore"]),
]
# the page only: a literal ? or * still finds text holding it word for word; ? is one character even for an emoji
PAGE_ONLY_NAMES = ["Where is he? I saw him.", "smile😀", "smilexx", "*he sighs", "a*cb"]
PAGE_ONLY = [("where is he?", ["Where is he? I saw him."]), ("smile?", ["smile😀"]), ("smile??", ["smilexx"]),
             ("*sighs", ["*he sighs"]), ("a*b", ["a*cb"])]     # a * in the text is plain text


def page_search():
    """The page's searchFn/has, run in Node on NAMES, give the expected names for every case."""
    html = open(os.path.join(h.ROOT, "dashboard.html"), encoding="utf-8").read()
    node = shutil.which("node")
    if not node:
        h.skip("page: wildcard search finds the right names", "Node is not installed")
        return
    start = html.index("let _sq = null")
    js = html[start:html.index("\n", html.index("const has = "))] + f"""
const names = {json.dumps(NAMES)}, cases = {json.dumps([q for q, _ in CASES])};
const pnames = {json.dumps(PAGE_ONLY_NAMES)}, pcases = {json.dumps([q for q, _ in PAGE_ONLY])};
const long = "a".repeat(300), t0 = Date.now(), slow = has("*a*a*a*a*z", long), ms = Date.now() - t0;
console.log(JSON.stringify([cases.map(q => names.filter(n => has(q.toLowerCase(), n))),
  pcases.map(q => pnames.filter(n => has(q, n))), [slow, ms]]));"""
    run = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=60)
    out = json.loads(run.stdout or "null") or [[], [], [None, None]]
    got, pgot, (slow, ms) = out
    for (q, want), g in zip(CASES, got):
        check(f"page: search {q!r} finds {want}", g == want, g)
    check("page: every case ran", len(got) == len(CASES), run.stderr[-500:])
    for (q, want), g in zip(PAGE_ONLY, pgot):
        check(f"page: search {q!r} finds {want}", g == want, g)
    # a regex of chained .* took minutes here (an adversarial pass); the matcher is linear
    check("page: a many-star pattern over a long text is quick (no catastrophic backtracking)",
          slow is False and ms is not None and ms < 200, (slow, ms))


def server_search():
    """like_pattern + SQLite LIKE ... ESCAPE (as find_objects / find_files use them) agree with the page."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (name TEXT)")
    db.executemany("INSERT INTO t VALUES (?)", [(n,) for n in NAMES])
    for q, want in CASES:
        got = [r[0] for r in db.execute("SELECT name FROM t WHERE lower(name) LIKE ? ESCAPE '\\' ORDER BY rowid",
                                        (D.like_pattern(q.lower()),))]
        check(f"server: search {q!r} finds {want}", got == want, got)
    src = open(os.path.join(h.ROOT, "nwn_dashboard.py"), encoding="utf-8").read()
    check("server: a search of only wildcards finds nothing (too many hits), like a 1-letter search",
          src.count('if len(q.replace("*", "").replace("?", "")) < 2:') == 2)
    check("server: every LIKE on search text has ESCAPE", src.count("LIKE ? ESCAPE") == 6, src.count("LIKE ? ESCAPE"))


def page_clear_button():
    """Every search box gets a clear button that empties it and tells the page as typing would."""
    html = open(os.path.join(h.ROOT, "dashboard.html"), encoding="utf-8").read()
    check("page: search boxes are given a clear button as pages draw them",
          "function addSearchClear(" in html and 'querySelectorAll("input[type=search]").forEach(addSearchClear)' in html
          and "new MutationObserver(" in html)
    check("page: the clear button empties the box and sends an input event (the page filters again)",
          'inp.value = ""; inp.dispatchEvent(new Event("input", {bubbles: true}))' in html)
    check("page: the button hides while the box is empty; the browser's own clear button is hidden",
          ".sx>input:placeholder-shown+.sxc{visibility:hidden}" in html and "::-webkit-search-cancel-button" in html)
    check("page: each search box explains the wildcards in its tooltip", "const SEARCH_TIP = " in html
          and "if (!inp.title) inp.title = SEARCH_TIP;" in html)
    # the search boxes outside filterBar filter through has() too
    check("page: hak editor, 2da editor and static-report search use has()",
          "has(q, r.name)" in html and "has(q, ...r.filter(v => v != null))" in html and "has(q, label(k))" in html)


def main():
    """Run every group of checks; returns the exit code (tests/_harness.summary)."""
    for fn in (page_search, server_search, page_clear_button):
        fn()
    return h.summary()


if __name__ == "__main__":
    sys.exit(main())
