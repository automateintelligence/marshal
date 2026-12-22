"""Tests for docs/decision-board.html: the real page runs in a headless browser on a fake store.

Each test opens the page, acts as its owner would (tap, type), and asserts on what is visible and on
the documents the page wrote. The owner ("Alex"), projects, sessions and questions are made up; the
page reads them from board.json, which board_sync.py builds from the workspace settings. Needs Chrome or Chromium: MARSHAL_BROWSER, one on PATH, or Playwright's
(`npx playwright install chromium-headless-shell`).
Run: python3 -I scripts/marshal/test_decision_board_page.py   (pytest collects it too)
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_sync as bs

PAGE = Path(__file__).resolve().parents[2] / "docs" / "decision-board.html"
NOW = "2026-12-17T20:00:00Z"  # 15:00 in New York, the time zone of SETTINGS
SETTINGS: dict[str, Any] = {
    "owner": "Alex",
    "timezone": "America/New_York",
    "projects": [
        {"code": "AT", "name": "Atlas"},
        {"code": "BC", "name": "Beacon"},
        {"code": "CO", "name": "Comet"},
        {"code": "DL", "name": "Delta"},
        {"code": "MSL", "name": "Marshal"},
        {"code": "EX", "name": "Echo"},
    ],
    "lastSessions": ["BC-Roadmap"],
}

BEFORE = r"""
<script>
const SETUP = __SETUP__;
(() => {
  const Real = Date; let offset = Real.parse(SETUP.now) - Real.now();
  window.Date = class extends Real {
    constructor(...a) { if (a.length) super(...a); else super(Real.now() + offset); }
    static now() { return Real.now() + offset; }
  };
  for (const [k, v] of Object.entries(SETUP.local)) localStorage.setItem(k, v);
  const store = window.store = SETUP.store, listeners = { answers: [], locks: [] }, onError = {};
  window.errors = []; window.failWrites = new Set(SETUP.fail);
  window.addEventListener("error", (e) => errors.push(String(e.message)));
  window.addEventListener("unhandledrejection", (e) => errors.push(String(e.reason)));
  // As the store documents it: data is frozen; a returning viewer may first get a copy saved on an
  // earlier visit (fromCache); a page's own write shows at once and is taken back if it fails.
  const deepFreeze = (v) => { if (v && typeof v === "object") { Object.values(v).forEach(deepFreeze); Object.freeze(v); } return v; };
  const copy = (d) => JSON.parse(JSON.stringify(d));
  const snap = (docs, fromCache) => ({ metadata: { fromCache, hasPendingWrites: false }, docs: Object.entries(docs).map(
    ([id, d]) => ({ id, data: () => deepFreeze(copy(d)) })) });
  const answered = {}; // collections the server has answered for
  const tell = (c) => { if (answered[c]) listeners[c].forEach((f) => f(snap(store[c], false))); };
  const raw = (c, id, d) => { store[c][id] = d; tell(c); };
  let other = 0; // a save on another device
  window.put = (c, id, d) => raw(c, id + "~other" + other++, d);
  window.loseListener = (c) => { listeners[c] = []; onError[c]({ code: "revoked", message: "gone" }); };
  window.holdWrites = {}; window.writes = [];
  window.arrivals = {}; window.serverAnswers = (c) => window.arrivals[c]();
  const db = { collection: (c) => ({
    onSnapshot: (f, failed) => {
      listeners[c].push(f); onError[c] = failed;
      if (SETUP.cached[c]) setTimeout(() => f(snap(SETUP.cached[c], true)), 0);
      const arrive = () => { answered[c] = true; tell(c); };
      // delay null: the server answers only when the test calls serverAnswers(c), never by the clock,
      // because the page's start-up time differs from one machine to the next.
      window.arrivals[c] = arrive;
      if (!(c in SETUP.delay)) setTimeout(arrive, 0); else if (SETUP.delay[c] !== null) setTimeout(arrive, SETUP.delay[c]);
    },
    doc: (id) => ({ set: async (d) => {
      const path = c + "/" + id.split("~")[0], old = store[c][id], mine = copy(d);
      writes.push([path, copy(d)]);
      raw(c, id, mine);
      await new Promise((ok) => setTimeout(ok, holdWrites[path] || 0));
      if (failWrites.has(path)) {
        if (store[c][id] === mine) { if (old === undefined) delete store[c][id]; else store[c][id] = old; tell(c); }
        throw new Error("offline");
      }
    } }),
  }) };
  // board.json and questions.json are files beside the page: they do not change while it is open.
  window.fetch = async (path) => {
    if (path === "board.json") {
      await new Promise((ok) => setTimeout(ok, SETUP.delay.settings || 0));
      return { ok: SETUP.delay.settings !== null, json: async () => copy(SETUP.settings) };
    }
    if (path !== "questions.json") throw new Error("no file " + path);
    await new Promise((ok) => setTimeout(ok, SETUP.delay.questions || 0));
    const rows = Object.entries(store.questions).map(([id, d]) => ({ id, ...copy(d) }));
    return { ok: SETUP.delay.questions !== null, json: async () => rows };
  };
  window.claude = { use: async () => db };
})();
</script>
"""

AFTER = r"""
<pre id="test-result"></pre>
<script>
(async () => {
  const tick = () => new Promise((r) => setTimeout(r, 30));
  const seen = (e) => e.checkVisibility();
  const all = (sel, root) => [...(root || document).querySelectorAll(sel)];
  const region = (name) => all("[aria-label]").find((e) => e.getAttribute("aria-label") === name && e.tagName !== "ARTICLE");
  const T = {
    tick,
    wait: (ms) => new Promise((r) => setTimeout(r, ms)),
    region,
    card: (id) => all("article").find((e) => e.getAttribute("aria-label") === id && seen(e)),
    ids: (root) => all("article", root).filter(seen).map((e) => e.getAttribute("aria-label")),
    text: (e) => (e && seen(e) ? e.innerText.replace(/\s+/g, " ").trim() : null),
    has: (what, root) => all("button, summary, label", root).some((e) => seen(e) && e.innerText.includes(what)),
    click: async (what, root) => {
      const hit = all("button, summary, label", root).find((e) => seen(e) && e.innerText.includes(what));
      if (!hit) throw new Error("nothing to tap: " + what);
      (hit.tagName === "LABEL" ? hit.querySelector("input") : hit).click(); await tick();
    },
    type: async (name, value, root) => {
      const box = all("input, textarea", root).find((e) => seen(e) && (e.getAttribute("aria-label") || (e.labels[0] || {}).innerText || "").startsWith(name));
      if (!box) throw new Error("no box: " + name);
      box.focus(); box.value = value; box.dispatchEvent(new Event("input", { bubbles: true })); await tick();
    },
  };
  let out;
  try { await tick(); out = { value: await (async () => { __SCRIPT__ })() }; }
  catch (e) { out = { error: String(e && e.stack || e) }; }
  out.store = store; out.errors = errors;
  document.getElementById("test-result").textContent = JSON.stringify(out);
})();
</script>
"""


def browser() -> str:
    found = os.environ.get("MARSHAL_BROWSER")
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        found = found or shutil.which(name)
    if not found:
        cache = Path.home() / ".cache" / "ms-playwright"
        shells = sorted(cache.glob("chromium_headless_shell-*/*/chrome-headless-shell"))
        found = str(shells[-1]) if shells else None
    if not found:
        raise RuntimeError(
            "these tests need Chrome or Chromium; set MARSHAL_BROWSER, or run "
            "`npx playwright install chromium-headless-shell`"
        )
    return found


def question(qid: str, **over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "project": qid.split("-")[0],
        "session": f"[{qid.split('-')[0]}] {qid.split('-')[1]} session",
        "asked": "2026-12-15",
        "status": "open",
        "blocker": False,
        "title": f"Title of {qid}",
        "why": "Because.",
        "options": [
            {"key": "a", "text": "Index one", "effect": "Cheap."},
            {"key": "b", "text": "Index two", "effect": "Fast."},
        ],
        "rec": "a",
        "blocks": "nothing yet",
        "link": "none",
    }
    doc.update(over)
    return doc


def answered(qid: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "status": "answered",
        "answer": "a",
        "answerNote": "go",
        "answeredAt": "2026-12-16T20:00:00Z",
        "answerSource": "board",
        "relayedAt": "2026-12-16T20:10:00Z",
        "relayedBy": "marshal",
    }
    base.update(over)
    return question(
        qid, **{k: v for k, v in base.items() if v is not None}
    )  # None drops a field


def records(collection: str, docs: dict[str, Any] | None) -> dict[str, Any]:
    """Documents as this page version saves them: one per save, named with its checksum."""
    return {
        f"{qid}~{bs.checksum(collection, qid, d)}": {**d, "taken": False}
        for qid, d in (docs or {}).items()
    }


def latest(docs: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, d in sorted(docs.items(), key=lambda kv: kv[1]["at"]):
        out[name.split("~")[0]] = d
    return out


class PageTests(unittest.TestCase):
    def run_page(
        self,
        questions: dict[str, Any],
        script: str,
        answers: dict[str, Any] | None = None,
        locks: dict[str, Any] | None = None,
        local: dict[str, str] | None = None,
        cached: dict[str, Any] | None = None,
        delay: dict[str, int | None] | None = None,
        old: bool = False,
        fail: list[str] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> Any:
        """Open the page on these documents, run the script, return its value. self.store holds
        the documents afterwards. cached: what this device saved on an earlier visit, shown first.
        delay: milliseconds until the server answers for a collection (None: never).
        old: the answers and locks were saved by the page version before this one.
        settings: what board.json holds (default SETTINGS).
        Afterwards self.records holds all documents, self.store the latest one per question."""
        setup = {
            "now": NOW,
            "settings": SETTINGS if settings is None else settings,
            "local": local or {},
            "cached": cached or {},
            "delay": delay or {},
            "fail": fail or [],
            "store": {
                "questions": questions,
                "answers": (answers or {}) if old else records("answers", answers),
                "locks": (locks or {}) if old else records("locks", locks),
            },
        }
        before = BEFORE.replace("__SETUP__", json.dumps(setup).replace("</", "<\\/"))
        page = PAGE.read_text(encoding="utf-8")
        text = page.replace("<body>", "<body>" + before, 1).replace(
            "</body>", AFTER.replace("__SCRIPT__", script) + "</body>", 1
        )
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "page.html"
            target.write_text(text, encoding="utf-8")
            done = subprocess.run(
                [
                    browser(),
                    "--headless",
                    "--no-sandbox",
                    "--disable-gpu",
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--virtual-time-budget=8000",
                    f"--user-data-dir={tmp}/profile",
                    "--dump-dom",
                    target.as_uri(),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        m = re.search(r'<pre id="test-result">(.*?)</pre>', done.stdout, re.DOTALL)
        self.assertTrue(m and m[1], f"the page gave no result: {done.stderr[-800:]}")
        assert m
        out = json.loads(html.unescape(m[1]))
        self.assertNotIn("error", out, out.get("error"))
        self.assertEqual(out["errors"], [])
        self.records = out["store"]
        self.store = {c: latest(self.records[c]) for c in ("answers", "locks")}
        return out.get("value")

    # --- summary and flow ---

    def test_summary_counts_sessions_questions_blockers_and_unsent_answers(
        self,
    ) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": question("AT-Query-Q1", blocker=True),
                "AT-Query-Q2": question("AT-Query-Q2"),
                "BC-Main-Q1": question("BC-Main-Q1"),
                "BC-Main-Q2": question("BC-Main-Q2"),  # answered on the board below
                "CO-UI-Q1": answered("CO-UI-Q1", relayedAt=None, relayedBy=None),
                "CO-UI-Q2": answered("CO-UI-Q2"),
                # A revised answer the session has not got yet.
                "CO-UI-Q3": answered("CO-UI-Q3", relayedAt="2026-12-16T19:00:00Z"),
                # The session gave this one itself; nothing to send.
                "CO-UI-Q4": answered(
                    "CO-UI-Q4", answerSource="session", relayedAt=None, relayedBy=None
                ),
            },
            'return T.text(T.region("Summary"));',
            answers={
                "BC-Main-Q2": {"choice": "a", "note": "", "at": "2026-12-17T19:00:00Z"}
            },
        )
        self.assertIn("2 sessions waiting on you", got)
        self.assertIn("3 open questions", got)
        self.assertIn("1 blocker", got)
        self.assertIn("3 answers not yet sent", got)

    def test_flow_numbers_use_seven_days_of_the_owners_time_zone(self) -> None:
        questions = {
            # Opened inside the window (Dec 11 to 17): four. Dec 10 is outside.
            "AT-Query-Q1": question("AT-Query-Q1", asked="2026-12-10"),
            "AT-Query-Q2": question("AT-Query-Q2", asked="2026-12-11"),
            "AT-Query-Q3": question("AT-Query-Q3", asked="2026-12-17"),
            # 04:59 UTC on the 11th is still the 10th in New York: outside the window.
            "AT-Query-Q4": answered(
                "AT-Query-Q4", asked="2026-12-01", answeredAt="2026-12-11T04:59:00Z"
            ),
            "AT-Query-Q5": answered(
                "AT-Query-Q5", asked="2026-12-12", answeredAt="2026-12-11T05:00:00Z"
            ),
            "AT-Query-Q6": answered(
                "AT-Query-Q6", asked="2026-12-13", answerSource="marshal"
            ),
            "AT-Query-Q7": answered(
                "AT-Query-Q7", asked="2026-12-01", answeredAt=None, answerSource=None
            ),
        }
        got = self.run_page(questions, 'return T.text(T.region("Flow"));')
        self.assertIn("Opened per day: 0.6", got)  # 4 / 7
        self.assertIn("Answered per day: 0.3 (yours 0.1)", got)  # 2 / 7, 1 / 7
        self.assertIn("Median age of open questions: 6 days", got)  # ages 7, 6, 0
        self.assertIn("Backlog: 10.5 days", got)  # 3 / (2 / 7)
        # Answers without a time change no number here.
        self.assertNotIn("recorded time", got)

    def test_backlog_with_no_answers_is_words_not_infinity(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            'return T.text(T.region("Flow"));',
        )
        self.assertIn("Backlog: no answers in 7 days", got)

    # --- Today and the tree ---

    def test_today_is_blockers_then_project_order_then_oldest(self) -> None:
        questions = {
            "DL-Div-Q1": question("DL-Div-Q1", blocker=True),
            "EX-Keys-Q1": question("EX-Keys-Q1", asked="2026-12-01"),
            "CO-UI-Q1": question("CO-UI-Q1"),
            "BC-Main-Q1": question("BC-Main-Q1"),
            "AT-Query-Q10": question("AT-Query-Q10"),
            "AT-Query-Q9": question("AT-Query-Q9"),
            "AT-Graph-Q50": question("AT-Graph-Q50", asked="2026-12-14"),
            "DL-Div-Q2": question("DL-Div-Q2"),
        }
        got = self.run_page(questions, 'return T.ids(T.region("Today"));')
        self.assertEqual(
            got,
            [
                "DL-Div-Q1",
                "AT-Graph-Q50",
                "AT-Query-Q9",
                "AT-Query-Q10",
                "BC-Main-Q1",
                "CO-UI-Q1",
                "DL-Div-Q2",
                "EX-Keys-Q1",
            ],
        )

    def test_today_holds_twenty_and_the_rest_is_in_the_tree_once(self) -> None:
        questions = {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in range(1, 24)}
        got = self.run_page(
            questions,
            """return { today: T.ids(T.region("Today")), tree: T.ids(T.region("By session")),
                        row: T.text(T.region("By session")) };""",
        )
        self.assertEqual(got["today"], [f"AT-Query-Q{n}" for n in range(1, 21)])
        self.assertEqual(got["tree"], ["AT-Query-Q21", "AT-Query-Q22", "AT-Query-Q23"])
        self.assertIn("20 in Today", got["row"])

    def test_today_folds_and_stays_folded_after_a_reload(self) -> None:
        questions = {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in range(1, 24)}
        kept = self.run_page(
            questions,
            """const before = T.ids(T.region("Today"));
               await T.click("Today", T.region("Today"));
               await T.type("Answer the numbered cards", "1a");
               const batch = T.text(T.region("Batch answers"));
               await T.type("Answer the numbered cards", "");
               return [before, T.ids(T.region("Today")), batch,
                       Object.fromEntries(Object.entries(localStorage))];""",
        )
        self.assertEqual(len(kept[0]), 20)
        self.assertEqual(kept[1], [])
        # The cards that are shown get the numbers: 1 is now the first card in the tree.
        self.assertIn("1 AT-Query-Q21: a", kept[2])
        got = self.run_page(
            questions,
            """const closed = T.ids(T.region("Today"));
               await T.click("Today", T.region("Today"));
               return [closed, T.ids(T.region("Today"))];""",
            local=kept[3],
        )
        self.assertEqual(got[0], [])
        self.assertEqual(got[1], kept[0])

    def test_search_reaches_cards_in_a_folded_today(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.click("Today", T.region("Today"));
               const closed = T.ids(T.region("Today"));
               await T.type("Search", "AT-Query-Q1");
               return [closed, T.ids(T.region("Today"))];""",
        )
        self.assertEqual(got, [[], ["AT-Query-Q1"]])

    def test_a_session_row_shows_counts_and_the_newest_session_name(self) -> None:
        questions = {
            "AT-Query-Q1": question("AT-Query-Q1", blocker=True, session="[AT] Old"),
            "AT-Query-Q2": question("AT-Query-Q2", session="[AT] New name"),
            "AT-Query-Q3": answered("AT-Query-Q3", session="[AT] Old"),
            "AT-Query-Q4": answered(
                "AT-Query-Q4", session="[AT] Old", answerSource="marshal"
            ),
            "AT-Query-Q12": question(
                "AT-Query-Q12", session="[AT] Newest name", asked="2026-12-16"
            ),
        }
        got = self.run_page(questions, 'return T.text(T.region("By session"));')
        self.assertIn("Atlas", got)
        self.assertIn("[AT] Newest name", got)
        self.assertNotIn("[AT] Old", got)
        self.assertIn("AT-Query: 3 of 5 waiting", got)
        self.assertIn("1 blocker", got)
        self.assertIn("1 Marshal's call", got)
        self.assertIn("1 answered", got)

    def test_sessions_with_no_open_question_are_hidden_until_the_switch(self) -> None:
        questions = {
            "AT-Query-Q1": question("AT-Query-Q1"),
            "BC-Main-Q1": answered("BC-Main-Q1"),
        }
        got = self.run_page(
            questions,
            """const before = T.text(T.region("By session"));
               await T.click("Show sessions with no open questions");
               return [before, T.text(T.region("By session"))];""",
        )
        self.assertNotIn("BC-Main", got[0])
        self.assertIn("BC-Main", got[1])
        self.assertIn("BC-Main: 0 of 1 waiting", got[1])

    # --- search ---

    def test_search_finds_an_id_a_word_or_a_session_name(self) -> None:
        questions = {
            "AT-Query-Q1": question("AT-Query-Q1", title="Which reader?"),
            "BC-Main-Q1": question("BC-Main-Q1", session="[BC] Camera work"),
            "CO-UI-Q1": question("CO-UI-Q1", why="The inbox is full."),
        }
        for words, want in (
            ("at-query-q1", ["AT-Query-Q1"]),
            ("camera", ["BC-Main-Q1"]),
            ("INBOX full", ["CO-UI-Q1"]),
            ("inbox reader", []),
        ):
            with self.subTest(words=words):
                got = self.run_page(
                    questions,
                    f"await T.type('Search', {json.dumps(words)}); return T.ids();",
                )
                self.assertEqual(got, want)

    def test_search_reaches_folded_and_closed_questions(self) -> None:
        questions = {
            "AT-Query-Q1": answered("AT-Query-Q1"),
            "AT-Query-Q2": answered("AT-Query-Q2", lockedAt="2026-12-17T01:00:00Z"),
            "AT-Query-Q3": question(
                "AT-Query-Q3", status="withdrawn", answerNote="moot"
            ),
        }
        got = self.run_page(
            questions,
            """const before = T.ids(); await T.type("Search", "at-query");
               const found = T.ids().sort(); await T.type("Search", "");
               return [before, found, T.ids()];""",
        )
        self.assertEqual(got, [[], ["AT-Query-Q1", "AT-Query-Q2", "AT-Query-Q3"], []])

    # --- answering on a card ---

    def test_saving_a_card_writes_his_answer_and_what_the_sync_needs(self) -> None:
        self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.click("Index two", T.card("AT-Query-Q1"));
               await T.type("Note", "  faster  ", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));""",
        )
        got = self.store["answers"]["AT-Query-Q1"]
        self.assertEqual(
            (set(got), got["choice"], got["note"], got["taken"]),
            ({"choice", "note", "at", "taken"}, "b", "faster", False),
        )
        self.assertTrue(got["at"].startswith("2026-12-17T20:00:"))
        self.assertEqual(self.store["locks"], {})

    def assert_signed(self) -> None:
        """Each record carries the checksum the sync computes; its line passes the sync's check."""
        for collection in ("answers", "locks"):
            for name, data in self.records[collection].items():
                qid, _, check = name.rpartition("~")
                self.assertEqual(check, bs.checksum(collection, qid, data))

    def test_the_page_and_the_sync_compute_the_same_checksum(self) -> None:
        # The last character is half an emoji, as a cut-off paste leaves it.
        note = r"é “x”\n<&> 😀 \\ end \ud83d"
        self.run_page(
            {
                "AT-Query-Q1": question("AT-Query-Q1"),
                "AT-Query-Q2": answered("AT-Query-Q2"),
            },
            f"""await T.click("Index two", T.card("AT-Query-Q1"));
               await T.type("Note", "{note}", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));
               await T.click("Your answers"); await T.click("Lock", T.card("AT-Query-Q2"));""",
        )
        self.assert_signed()
        self.assertEqual(len(self.records["answers"]) + len(self.records["locks"]), 2)
        self.assertEqual(
            self.store["answers"]["AT-Query-Q1"]["note"],
            "é “x”\n<&> 😀 \\ end \ufffd",
        )

    def test_a_second_save_is_a_second_record_and_the_first_stays(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.click("Index one", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));"""
            + self.open_change()
            + """await T.click("Index two", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));
               return T.text(T.card("AT-Query-Q1"));""",
        )
        self.assertIn("Answer: b (Index two)", got)
        self.assertEqual(
            sorted(d["choice"] for d in self.records["answers"].values()), ["a", "b"]
        )

    def test_of_two_answers_of_the_same_moment_the_greater_name_counts(self) -> None:
        # Two devices; the sync picks the same one (test_board_sync.py).
        at = "2026-12-17T19:00:00.000Z"
        both = {
            name: {**data, "taken": False}
            for c in ("a", "b")
            for data in [{"choice": c, "note": "", "at": at}]
            for name in [f"AT-Query-Q1~{bs.checksum('answers', 'AT-Query-Q1', data)}"]
        }
        want = both[max(both)]["choice"]
        for order in (sorted(both), sorted(both, reverse=True)):
            got = self.run_page(
                {"AT-Query-Q1": question("AT-Query-Q1")},
                """await T.click("Your answers (1)"); return T.text(T.card("AT-Query-Q1"));""",
                answers={name: both[name] for name in order},
                old=True,
            )
            self.assertIn(f"Answer: {want} (", got)

    def test_a_same_time_winner_arriving_after_sync_still_replaces_the_file(self) -> None:
        qid, at = "AT-Query-Q1", "2026-12-17T19:00:00.000Z"
        both = records("answers", {qid: {"choice": "a", "note": "", "at": at}})
        both.update(records("answers", {qid: {"choice": "b", "note": "", "at": at}}))
        first, winner = sorted(both)
        for current_name in (first, winner):
            with self.subTest(current_name=current_name):
                got = self.run_page(
                    {
                        qid: answered(
                            qid, answer=both[current_name]["choice"], answerNote="",
                            answeredAt=at, answerKey=current_name,
                            relayedAt="2026-12-17T19:01:00Z",
                        )
                    },
                    """await T.click("Your answers (1)");
                       return [T.text(T.card("AT-Query-Q1")), T.text(T.region("Summary"))];""",
                    answers=both,
                    old=True,
                )
                self.assertIn(f"Answer: {both[winner]['choice']} (", got[0])
                self.assertIn(
                    "1 answer not yet sent" if current_name == first else "0 answers not yet sent",
                    got[1],
                )

    def test_a_same_time_record_does_not_replace_a_legacy_answer_without_a_key(self) -> None:
        qid, at = "AT-Query-Q1", "2026-12-17T19:00:00.000Z"
        got = self.run_page(
            {qid: answered(qid, answer="a", answeredAt=at)},
            """await T.click("Your answers (1)"); return T.text(T.card("AT-Query-Q1"));""",
            answers={qid: {"choice": "b", "note": "", "at": at}},
        )
        self.assertIn("Answer: a (", got)

    def test_what_the_page_before_this_one_saved_is_carried_over_once(self) -> None:
        # Those records have no checksum and no "taken", so the sync would never ask for them.
        at = "2026-12-17T19:00:00.000Z"
        waiting = {"choice": "b", "note": "é  two\nlines", "at": at}
        known = {"choice": "a", "note": "go", "at": "2026-12-16T20:00:00Z"}
        lock = {"answer": "b", "answeredAt": at, "at": "2026-12-17T19:01:00.000Z"}
        questions = {
            "AT-Query-Q1": question("AT-Query-Q1"),
            "AT-Query-Q2": answered("AT-Query-Q2"),  # the file has this one already
        }
        got = self.run_page(
            questions,
            """await T.wait(100); await T.click("Show locked and closed");
               return [writes.length, T.text(T.card("AT-Query-Q1"))];""",
            answers={"AT-Query-Q1": waiting, "AT-Query-Q2": known},
            locks={"AT-Query-Q1": lock},
            old=True,
        )
        self.assertEqual(got[0], 2)
        self.assertIn("locked", got[1].lower())
        new = {
            c: {k: v for k, v in self.records[c].items() if "~" in k}
            for c in ("answers", "locks")
        }
        self.assertEqual(list(new["answers"].values()), [{**waiting, "taken": False}])
        self.assertEqual(
            list(new["locks"].values()), [{**lock, "source": "board", "taken": False}]
        )
        self.records = new
        self.assert_signed()

    def test_a_carry_over_that_fails_is_said(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.wait(100); return document.getElementById("msg").innerText;""",
            answers={
                "AT-Query-Q1": {
                    "choice": "b",
                    "note": "",
                    "at": "2026-12-17T19:00:00.000Z",
                }
            },
            old=True,
            fail=["answers/AT-Query-Q1"],
        )
        self.assertIn("saved on the earlier page", got)

    def test_a_failed_save_says_so_and_keeps_the_choice(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """failWrites.add("answers/AT-Query-Q1");
               await T.click("Index two", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));
               return [T.text(T.card("AT-Query-Q1")),
                       T.card("AT-Query-Q1").querySelector("input:checked").id];""",
        )
        self.assertIn("Could not save", got[0])
        self.assertTrue(got[1].endswith("-b"))
        self.assertEqual(self.store["answers"], {})

    def test_the_batch_box_says_on_the_page_what_it_is_for(self) -> None:
        # An unlabelled box does not say what it is for.
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """return T.text(T.region("Batch answers").querySelector("label"));""",
        )
        self.assertTrue(got.startswith("Answer the numbered cards"), got)

    def test_batch_shows_the_meaning_then_saves_every_answer(self) -> None:
        yn = [
            {"key": "y", "text": "Yes, merge", "effect": ""},
            {"key": "n", "text": "No", "effect": ""},
        ]
        questions = {
            "AT-Query-Q1": question("AT-Query-Q1"),
            "AT-Query-Q2": question("AT-Query-Q2", options=yn, rec="y"),
            "AT-Query-Q3": question("AT-Query-Q3"),
        }
        got = self.run_page(
            questions,
            """await T.type("Answer the numbered cards", "1b, 2Y");
               const shown = T.text(T.region("Batch answers"));
               const early = JSON.stringify(store.answers);
               await T.click("Save 2 answers");
               return [shown, early, T.ids(T.region("Today"))];""",
        )
        self.assertIn("1 AT-Query-Q1: b (Index two)", got[0])
        self.assertIn("2 AT-Query-Q2: y (Yes, merge)", got[0])
        self.assertEqual(got[1], "{}")
        self.assertEqual(got[2], ["AT-Query-Q3"])
        self.assertEqual(
            {k: v["choice"] for k, v in self.store["answers"].items()},
            {"AT-Query-Q1": "b", "AT-Query-Q2": "y"},
        )
        self.assertEqual(
            set(self.store["answers"]["AT-Query-Q1"]),
            {"choice", "note", "at", "taken"},
        )

    def test_batch_flags_what_it_cannot_save_and_keeps_it_in_the_box(self) -> None:
        questions = {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in range(1, 5)}
        got = self.run_page(
            questions,
            """await T.type("Answer the numbered cards", "1a 2y 9a 3a 3b hello");
               const shown = T.text(T.region("Batch answers"));
               await T.click("Save 1 answer");
               return [shown, T.region("Batch answers").querySelector("input").value];""",
        )
        self.assertIn("2y: not saved, AT-Query-Q2 has a or b", got[0])
        self.assertIn("9a: not saved, no question has number 9", got[0])
        self.assertIn("3: not saved, two answers for AT-Query-Q3", got[0])
        self.assertIn("hello: not understood", got[0])
        self.assertEqual(list(self.store["answers"]), ["AT-Query-Q1"])
        self.assertEqual(got[1], "2y 9a 3a 3b hello")

    def reload(self, questions: dict[str, Any], script: str, typed: str) -> Any:
        """Type into the batch box of one page, then open the page again on other questions."""
        two = {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in (1, 2)}
        kept = self.run_page(
            two,
            f"""await T.type("Answer the numbered cards", {json.dumps(typed)});
               return Object.fromEntries(Object.entries(localStorage));""",
        )
        return self.run_page(questions, script, local=kept)

    SHOWN = """return [T.region("Batch answers").querySelector("input").value,
                       T.text(T.region("Batch answers"))];"""

    def test_a_reload_keeps_the_typed_numbers_on_their_cards(self) -> None:
        # A new version of the page reloads it. A new blocker is now first in Today.
        got = self.reload(
            {
                "AT-Query-Q0": question("AT-Query-Q0", blocker=True),
                "AT-Query-Q1": question("AT-Query-Q1"),
                "AT-Query-Q2": question("AT-Query-Q2"),
            },
            """const shown = T.text(T.region("Batch answers")), first = T.ids(T.region("Today"))[0];
               const label = T.text(T.card("AT-Query-Q0")); await T.click("Save 2 answers");
               return [first, label, shown, T.text(T.card("AT-Query-Q0")), localStorage.length];""",
            "1a 2b",
        )
        self.assertEqual(got[0], "AT-Query-Q0")
        self.assertFalse(got[1].startswith("1 "))
        self.assertIn("1 AT-Query-Q1: a", got[2])
        self.assertTrue(got[3].startswith("1 "))
        self.assertEqual(
            {k: v["choice"] for k, v in self.store["answers"].items()},
            {"AT-Query-Q1": "a", "AT-Query-Q2": "b"},
        )

    def test_a_reload_does_not_answer_a_card_that_changed(self) -> None:
        for change in (
            {"why": "Production; deletes stored data."},
            {"blocks": "the release"},
            {
                "options": [
                    {"key": "a", "text": "Delete it all", "effect": ""},
                    {"key": "b", "text": "Keep it", "effect": ""},
                ]
            },
        ):
            with self.subTest(change=change):
                got = self.reload(
                    {
                        "AT-Query-Q1": question("AT-Query-Q1", **change),
                        "AT-Query-Q2": question("AT-Query-Q2"),
                    },
                    self.SHOWN,
                    "1a 2b",
                )
                self.assertEqual(got[0], "1a 2b")
                self.assertIn("1a: not saved, no question has number 1", got[1])
                self.assertIn("2 AT-Query-Q2: b", got[1])
                self.assertIn("Save 1 answer", got[1])

    def test_a_question_answered_elsewhere_while_he_types_is_not_overwritten(
        self,
    ) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": question("AT-Query-Q1"),
                "AT-Query-Q2": question("AT-Query-Q2"),
            },
            """await T.type("Answer the numbered cards", "1a 2a");
               put("answers", "AT-Query-Q1", { choice: "b", note: "phone", at: "2026-12-17T19:59:00Z" });
               await T.tick();
               const shown = T.text(T.region("Batch answers"));
               await T.click("Save 1 answer");
               return shown;""",
        )
        self.assertIn("1a: not saved, AT-Query-Q1 is already answered", got)
        self.assertEqual(self.store["answers"]["AT-Query-Q1"]["choice"], "b")

    def test_a_failed_batch_entry_stays_in_the_box(self) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": question("AT-Query-Q1"),
                "AT-Query-Q2": question("AT-Query-Q2"),
            },
            """failWrites.add("answers/AT-Query-Q1");
               await T.type("Answer the numbered cards", "1a 2a"); await T.click("Save 2 answers");
               return [T.region("Batch answers").querySelector("input").value,
                       T.text(T.region("Batch answers"))];""",
        )
        self.assertEqual(got[0], "1a")
        self.assertIn("1a: Could not save", got[1])
        self.assertEqual(list(self.store["answers"]), ["AT-Query-Q2"])

    def test_a_note_typed_on_the_card_goes_with_the_batch_answer(self) -> None:
        self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.type("Note", "only for now", T.card("AT-Query-Q1"));
               await T.type("Answer the numbered cards", "1a"); await T.click("Save 1 answer");""",
        )
        self.assertEqual(self.store["answers"]["AT-Query-Q1"]["note"], "only for now")

    def test_a_card_whose_keys_cannot_be_typed_has_no_batch_number(self) -> None:
        # "49 1a 2a 3a" must never answer cards 1, 2 and 3 for the question with that key.
        many = [
            {"key": "1a 2a 3a", "text": "All as recommended", "effect": ""},
            {"key": "other", "text": "Something else", "effect": ""},
        ]
        got = self.run_page(
            {
                "AT-Query-Q1": question("AT-Query-Q1", options=many, rec=""),
                "AT-Query-Q2": question("AT-Query-Q2"),
                "AT-Query-Q3": question("AT-Query-Q3", options=[], rec=""),
            },
            """await T.type("Answer the numbered cards", "1a"); return [T.text(T.card("AT-Query-Q1")),
               T.text(T.card("AT-Query-Q3")), T.text(T.region("Batch answers"))];""",
        )
        self.assertIn("answer on the card", got[0].lower())
        self.assertIn("answer on the card", got[1].lower())
        self.assertIn("1 AT-Query-Q2: a (Index one)", got[2])

    def test_an_answer_arriving_during_a_batch_save_is_not_overwritten(self) -> None:
        got = self.run_page(
            {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in (1, 2, 3)},
            """holdWrites["answers/AT-Query-Q1"] = 200;
               await T.type("Answer the numbered cards", "1a 2a 3a"); await T.click("Save 3 answers");
               put("answers", "AT-Query-Q2", { choice: "b", note: "phone", at: "2026-12-17T20:00:01Z" });
               await T.wait(400);
               return [T.region("Batch answers").querySelector("input").value,
                       T.text(T.region("Batch answers"))];""",
        )
        self.assertEqual(self.store["answers"]["AT-Query-Q2"]["note"], "phone")
        self.assertEqual(self.store["answers"]["AT-Query-Q1"]["choice"], "a")
        self.assertEqual(self.store["answers"]["AT-Query-Q3"]["choice"], "a")
        self.assertEqual(got[0], "2a")
        self.assertIn("already answered", got[1])

    def test_cards_waiting_in_a_batch_are_closed_until_they_are_saved(self) -> None:
        got = self.run_page(
            {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in (1, 2, 3)},
            """holdWrites["answers/AT-Query-Q1"] = 200;
               await T.type("Note", "my note", T.card("AT-Query-Q2"));
               await T.type("Answer the numbered cards", "1a 2a"); await T.click("Save 2 answers");
               const open = (id) => [...T.card(id).querySelectorAll("textarea, input, button")].filter((e) => !e.disabled).length;
               const held = [open("AT-Query-Q2"), open("AT-Query-Q3") > 0];
               await T.wait(400); return held;""",
        )
        self.assertEqual(got, [0, True])
        self.assertEqual(self.store["answers"]["AT-Query-Q2"]["note"], "my note")

    def test_a_batch_stops_writing_when_the_page_loses_its_data(self) -> None:
        got = self.run_page(
            {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in (1, 2)},
            """holdWrites["answers/AT-Query-Q1"] = 200;
               await T.type("Answer the numbered cards", "1a 2a"); await T.click("Save 2 answers");
               loseListener("locks"); await T.wait(400);
               return T.region("Batch answers").querySelector("input").value;""",
        )
        self.assertEqual(list(self.store["answers"]), ["AT-Query-Q1"])
        self.assertEqual(got, "2a")

    def test_leaving_the_batch_box_keeps_the_save_button_he_is_tapping(self) -> None:
        # A tap first takes the focus from the box; a button rebuilt at that moment loses the tap.
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.type("Answer the numbered cards", "1a");
               const b = [...document.querySelectorAll("button")].find((x) => x.innerText === "Save 1 answer");
               document.activeElement.blur(); await T.tick(); return b.isConnected;""",
        )
        self.assertTrue(got)

    # --- changing an answer ---

    def open_change(self) -> str:
        return """await T.click("Your answers (1)");
                  await T.click("Change answer", T.card("AT-Query-Q1"));"""

    def test_changing_only_the_note_keeps_the_choice(self) -> None:
        self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1", answer="b", answerNote="old")},
            self.open_change()
            + """const c = T.card("AT-Query-Q1");
               if (c.querySelector("textarea").value !== "old") throw new Error("the note is gone");
               await T.type("Note", "old, because it is faster", c);
               await T.click("Save answer", T.card("AT-Query-Q1"));""",
        )
        got = self.store["answers"]["AT-Query-Q1"]
        self.assertEqual(
            (got["choice"], got["note"]), ("b", "old, because it is faster")
        )

    def test_adding_a_reason_to_a_marshals_call_keeps_the_choice(self) -> None:
        self.run_page(
            {
                "AT-Query-Q1": answered(
                    "AT-Query-Q1",
                    answer="b",
                    answerSource="marshal",
                    answerNote="Marshal's call: cheap",
                )
            },
            """await T.click("Marshal's calls (1)");
               await T.click("Change answer", T.card("AT-Query-Q1"));
               await T.type("Note", "my reason", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));""",
        )
        got = self.store["answers"]["AT-Query-Q1"]
        self.assertEqual((got["choice"], got["note"]), ("b", "my reason"))

    def test_an_unchanged_answer_cannot_be_saved_again(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1")},
            self.open_change()
            + """return [...T.card("AT-Query-Q1").querySelectorAll("button")]
                 .find((b) => b.innerText === "Save answer").disabled;""",
        )
        self.assertTrue(got)

    def test_every_save_of_one_question_gets_a_later_time(self) -> None:
        # The file's answer is dated after this device's clock, so the clock alone cannot order them.
        got = self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1", answeredAt="2026-12-17T20:30:00Z")},
            """await T.click("Your answers (1)");
               for (const note of ["one", "two", "three"]) {
                 await T.click("Change answer", T.card("AT-Query-Q1"));
                 await T.type("Note", note, T.card("AT-Query-Q1"));
                 await T.click("Save answer", T.card("AT-Query-Q1"));
               }
               return writes.map(([, d]) => Date.parse(d.at));""",
        )
        self.assertEqual(len(got), 3)
        self.assertLess(got[0], got[1])
        self.assertLess(got[1], got[2])

    def test_nothing_can_be_typed_into_an_answer_while_it_is_being_saved(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1")},
            self.open_change()
            + """holdWrites["answers/AT-Query-Q1"] = 300;
               await T.type("Note", "first", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));
               const form = [...T.card("AT-Query-Q1").querySelectorAll("textarea, button, input")];
               const open = form.filter((e) => !e.disabled).length;
               await T.wait(500); return open;""",
        )
        self.assertEqual(got, 0)
        self.assertEqual(self.store["answers"]["AT-Query-Q1"]["note"], "first")

    def test_a_failed_change_keeps_what_he_typed(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1")},
            self.open_change()
            + """failWrites.add("answers/AT-Query-Q1");
               await T.type("Note", "long reason", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1")); await T.tick();
               return [T.card("AT-Query-Q1").querySelector("textarea").value,
                       T.text(T.card("AT-Query-Q1"))];""",
        )
        self.assertEqual(got[0], "long reason")
        self.assertIn("Could not save", got[1])

    def test_old_cached_copies_of_answers_are_not_taken_for_drafts(self) -> None:
        # The first page version stored a copy of every saved answer with touched: false.
        old = {
            "AT-Query-Q1": {"choice": "a", "note": "old reason", "touched": False},
            "AT-Query-Q2": {"choice": "b", "note": "typed, not saved", "touched": True},
        }
        got = self.run_page(
            {
                "AT-Query-Q1": answered("AT-Query-Q1", answer="b", answerNote="new"),
                "AT-Query-Q2": question("AT-Query-Q2"),
            },
            self.open_change()
            + """const one = T.card("AT-Query-Q1"), two = T.card("AT-Query-Q2");
               return [one, two].map((c) => [c.querySelector("input:checked").id.slice(-1), c.querySelector("textarea").value]);""",
            local={"decision-board-drafts-v1": json.dumps(old)},
        )
        self.assertEqual(got, [["b", "new"], ["b", "typed, not saved"]])

    def test_a_draft_for_an_answer_he_has_since_changed_elsewhere_is_dropped(
        self,
    ) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.click("Index one", T.card("AT-Query-Q1"));
               await T.type("Note", "not saved", T.card("AT-Query-Q1"));
               put("answers", "AT-Query-Q1", { choice: "b", note: "phone", at: "2026-12-17T20:00:01Z" });
               await T.tick();"""
            + self.open_change()
            + """const c = T.card("AT-Query-Q1");
               return [c.querySelector("input:checked").id.slice(-1), c.querySelector("textarea").value];""",
        )
        self.assertEqual(got, ["b", "phone"])

    def test_a_chosen_option_can_be_changed_to_his_own_answer(self) -> None:
        words = "Neither option; defer this."
        for kind, doc, start in (
            (
                "open card",
                question("AT-Query-Q1"),
                'await T.click("Index one", T.card("AT-Query-Q1"));',
            ),
            ("saved answer", answered("AT-Query-Q1"), self.open_change()),
        ):
            with self.subTest(kind=kind):
                self.run_page(
                    {"AT-Query-Q1": doc},
                    start
                    + f"""await T.click("None of these", T.card("AT-Query-Q1"));
                       await T.type("Note", {json.dumps(words)}, T.card("AT-Query-Q1"));
                       await T.click("Save answer", T.card("AT-Query-Q1"));""",
                )
                got = self.store["answers"]["AT-Query-Q1"]
                self.assertEqual((got["choice"], got["note"]), ("", words))

    def test_an_emptied_answer_cannot_be_saved(self) -> None:
        # An empty record would erase the answer on the board and be refused by the sync.
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            self.open_change()
            + """await T.type("Note", "  ", T.card("AT-Query-Q1"));
               return [...T.card("AT-Query-Q1").querySelectorAll("button")]
                 .find((b) => b.innerText === "Save answer").disabled;""",
            answers={
                "AT-Query-Q1": {
                    "choice": "",
                    "note": "neither",
                    "at": "2026-12-17T19:00:00Z",
                }
            },
        )
        self.assertTrue(got)

    def test_an_old_answer_in_free_wording_survives_a_change_of_the_note(self) -> None:
        # Many answers from before the sync are not an exact option key.
        self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1", answer="a (finish)")},
            self.open_change()
            + """await T.type("Note", "because", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));""",
        )
        got = self.store["answers"]["AT-Query-Q1"]
        self.assertEqual((got["choice"], got["note"]), ("a (finish)", "because"))

    def test_an_old_answer_in_free_wording_can_be_replaced_by_an_option(self) -> None:
        self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1", answer="a (finish)")},
            self.open_change()
            + """await T.click("Index two", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));""",
        )
        self.assertEqual(self.store["answers"]["AT-Query-Q1"]["choice"], "b")

    def test_a_revision_typed_on_the_first_page_version_is_kept(self) -> None:
        old = {"AT-Query-Q1": {"choice": "b", "note": "revision", "touched": True}}
        got = self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1")},
            self.open_change()
            + """const c = T.card("AT-Query-Q1");
               return [c.querySelector("input:checked").id.slice(-1), c.querySelector("textarea").value, T.text(c)];""",
            local={"decision-board-drafts-v1": json.dumps(old)},
        )
        self.assertEqual(got[:2], ["b", "revision"])
        self.assertIn("not saved yet", got[2])

    def test_a_live_update_does_not_interrupt_typing(self) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": question("AT-Query-Q1"),
                "AT-Query-Q2": question("AT-Query-Q2"),
            },
            """await T.type("Note", "half a sentence", T.card("AT-Query-Q2"));
               document.activeElement.setSelectionRange(4, 4);
               put("answers", "AT-Query-Q1", { choice: "a", note: "", at: "2026-12-17T20:00:01Z" }); await T.tick();
               const e = document.activeElement;
               return [e.tagName, e.closest("article") && e.closest("article").getAttribute("aria-label"), e.value, e.selectionStart];""",
        )
        self.assertEqual(got, ["TEXTAREA", "AT-Query-Q2", "half a sentence", 4])

    def test_his_board_answer_beats_a_marshals_call_of_the_same_time(self) -> None:
        # The sync rules the same way, whatever the times.
        at = "2026-12-17T19:00:00Z"
        got = self.run_page(
            {
                "AT-Query-Q1": answered(
                    "AT-Query-Q1", answerSource="marshal", answeredAt=at
                )
            },
            """await T.click("Your answers (1)"); return T.text(T.card("AT-Query-Q1"));""",
            answers={"AT-Query-Q1": {"choice": "b", "note": "", "at": at}},
        )
        self.assertIn("Answer: b (Index two)", got)

    # --- what has loaded ---

    def test_the_session_header_separates_its_name_from_counts_that_add_up(
        self,
    ) -> None:
        # Name and counts once ran together: "AT-Search4 waiting" on a group of nine questions.
        name = "[AT] Search dogfood plan 4"
        ids = [f"AT-Search-Q{n}" for n in range(77, 86)]
        reply = {"choice": "a", "note": "", "at": "2026-12-17T19:00:00Z"}
        for done in (0, 5):
            with self.subTest(answered=done):
                got = self.run_page(
                    {i: question(i, session=name) for i in ids},
                    'return T.text(T.region("By session"));',
                    answers={i: reply for i in ids[:done]},
                )
                self.assertIn(f"{name} · AT-Search: {9 - done} of 9 waiting", got)
                self.assertIn(f"{done} answered", got)

    def test_a_copy_saved_on_this_device_is_named_and_counts_and_saves_nothing(
        self,
    ) -> None:
        got = self.run_page(
            {f"AT-Query-Q{n}": question(f"AT-Query-Q{n}") for n in (1, 2, 3)},
            """const look = () => [T.text(document.getElementById("status")) || "", T.text(T.region("Summary")) || "",
                 T.text(T.region("By session")) || "", document.querySelectorAll("button.save:not([disabled])").length];
               await T.click("Index one", T.card("AT-Query-Q1")); const before = look();
               serverAnswers("answers"); serverAnswers("locks"); await T.tick(); return [before, look()];""",
            cached={"answers": {}, "locks": {}},
            delay={"answers": None, "locks": None},
        )
        before, after = got
        self.assertIn("saved on this device", before[0])
        self.assertEqual(before[1], "")
        self.assertNotIn("waiting", before[2])
        self.assertEqual(before[3], 0)
        self.assertEqual(after[0], "")
        self.assertIn("3 open questions", after[1])
        self.assertIn("3 of 3 waiting", after[2])
        self.assertEqual(after[3], 1)

    def test_a_missing_questions_file_is_said_and_nothing_can_be_saved(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """return [T.text(document.getElementById("status")), T.ids()];""",
            delay={"questions": None},
        )
        self.assertIn("questions could not be loaded", got[0])
        self.assertEqual(got[1], [])

    def test_questions_are_not_shown_as_waiting_before_the_answers_have_loaded(
        self,
    ) -> None:
        for late in ("answers", "locks"):
            with self.subTest(late=late):
                got = self.run_page(
                    {"AT-Query-Q1": question("AT-Query-Q1")},
                    f"""const first = [T.ids(), T.text(T.region("Summary"))];
                       serverAnswers("{late}"); await T.tick();
                       return [first, T.text(T.region("Summary"))];""",
                    answers={
                        "AT-Query-Q1": {
                            "choice": "a",
                            "note": "",
                            "at": "2026-12-17T19:00:00Z",
                        }
                    },
                    delay={late: None},
                )
                self.assertEqual(got[0][0], [])
                self.assertIn(got[0][1], (None, ""))
                self.assertIn("0 open questions", got[1])

    # --- review and lock ---

    def test_an_answer_that_changes_before_lock_all_is_confirmed_is_not_locked(
        self,
    ) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": answered("AT-Query-Q1"),
                "AT-Query-Q2": answered("AT-Query-Q2"),
            },
            """await T.click("Your answers (2)"); await T.click("Lock all shown (2)");
               put("answers", "AT-Query-Q1", { choice: "b", note: "", at: "2026-12-17T20:00:01Z" }); await T.tick();
               await T.click("Yes, lock these 2"); return document.body.innerText;""",
        )
        self.assertEqual(list(self.store["locks"]), ["AT-Query-Q2"])
        self.assertIn("AT-Query-Q1 changed", got)

    def test_marshals_calls_and_his_answers_wait_in_separate_folded_groups(
        self,
    ) -> None:
        questions = {
            "AT-Query-Q1": answered("AT-Query-Q1", answerSource="marshal"),
            # Before the sync a Marshal's call was marked only in the note.
            "AT-Query-Q2": answered(
                "AT-Query-Q2",
                answerSource=None,
                answeredAt=None,
                answerNote="Marshal's call 2026-12-09: reversible.",
            ),
            "AT-Query-Q3": answered("AT-Query-Q3", answerSource=None, answeredAt=None),
            # The owner's own answer that mentions one is still theirs.
            "AT-Query-Q4": answered(
                "AT-Query-Q4", answerNote="I overturn Marshal's call"
            ),
            "AT-Query-Q5": answered(
                "AT-Query-Q5", status="done", doneNote="landed in #1"
            ),
        }
        got = self.run_page(
            questions,
            """const folded = T.ids();
               await T.click("Marshal's calls (2)"); const calls = T.ids();
               await T.click("Marshal's calls (2)");
               await T.click("Your answers (3)"); return [folded, calls, T.ids()];""",
        )
        self.assertEqual(got[0], [])
        self.assertEqual(got[1], ["AT-Query-Q1", "AT-Query-Q2"])
        self.assertEqual(got[2], ["AT-Query-Q3", "AT-Query-Q4", "AT-Query-Q5"])

    def test_an_old_answer_says_so_when_nobody_recorded_who_gave_it(self) -> None:
        bare = {"answerSource": None, "answeredAt": None}
        got = self.run_page(
            {
                "AT-Query-Q1": answered("AT-Query-Q1", **bare),
                "AT-Query-Q2": answered(
                    "AT-Query-Q2", answerNote="Answered by Marshal 2026-12-08", **bare
                ),
                "AT-Query-Q3": answered(
                    "AT-Query-Q3", answer="a (Marshal's call)", **bare
                ),
            },
            """await T.click("Marshal's calls (2)"); await T.click("Your answers (1)");
               return T.text(T.card("AT-Query-Q1")).toLowerCase();""",
        )
        self.assertIn("who decided is not recorded", got)
        self.assertNotIn("your answer ", got)

    def test_lock_writes_what_the_card_showed_and_touches_no_answer(self) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": answered("AT-Query-Q1"),
                "AT-Query-Q2": answered(
                    "AT-Query-Q2", answeredAt=None, answerSource=None
                ),
            },
            """await T.click("Your answers");
               await T.click("Lock", T.card("AT-Query-Q1"));
               await T.click("Lock", T.card("AT-Query-Q2"));
               const left = T.ids();
               await T.click("Show locked and closed");
               return [left, T.text(T.card("AT-Query-Q1"))];""",
        )
        locks = self.store["locks"]
        self.assertEqual(
            (locks["AT-Query-Q1"]["answer"], locks["AT-Query-Q1"]["answeredAt"]),
            ("a", "2026-12-16T20:00:00Z"),
        )
        self.assertEqual(
            (locks["AT-Query-Q2"]["answer"], locks["AT-Query-Q2"]["answeredAt"]),
            ("a", ""),
        )
        self.assertEqual(
            set(locks["AT-Query-Q1"]),
            {"answer", "source", "answeredAt", "at", "taken"},
        )
        self.assertEqual(self.store["answers"], {})
        self.assertEqual(got[0], [])
        self.assertIn("locked", got[1].lower())

    def test_a_review_names_the_exact_answer_when_two_notes_share_a_time(self) -> None:
        qid, at = "AT-Query-Q1", "2026-12-17T19:00:00.000Z"
        both = {}
        for note in ("first reason", "second reason"):
            both.update(records("answers", {qid: {"choice": "a", "note": note, "at": at}}))
        first, winner = sorted(both)
        for action, state in (("Lock", None), ("Archive", "archived")):
            with self.subTest(action=action):
                stale = {
                    "answer": "a", "source": "board", "answeredAt": at,
                    "at": "2026-12-17T19:01:00.000Z", "answerKey": first,
                }
                got = self.run_page(
                    {qid: answered(qid, answeredAt=at, answerKey=first,
                                   answerNote=both[first]["note"])},
                    f"""await T.click("Your answers (1)");
                        const before = T.text(T.card("{qid}"));
                        await T.click("{action}", T.card("{qid}")); return before;""",
                    answers=both,
                    locks=records("locks", {qid: stale}),
                    old=True,
                )
                self.assertIn(both[winner]["note"], got)
                self.assertIn("not locked", got.lower())
                saved = self.store["locks"][qid]
                self.assertEqual(saved["answerKey"], winner)
                self.assertEqual(saved.get("state"), state)
                name = qid + "~" + bs.checksum("locks", qid, saved)
                self.assertIn(name, self.records["locks"])

    def test_lock_all_cannot_be_confirmed_after_the_page_loses_its_data(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1")},
            """await T.click("Your answers (1)"); await T.click("Lock all shown (1)");
               loseListener("answers"); await T.tick(); await T.click("Yes, lock these 1");
               return T.text(document.getElementById("status"));""",
        )
        self.assertEqual(self.store["locks"], {})
        self.assertIn("answers could not be loaded", got)

    def test_lock_all_names_the_count_asks_again_and_locks_only_that_group(
        self,
    ) -> None:
        questions = {
            "AT-Query-Q1": answered("AT-Query-Q1", answerSource="marshal"),
            "AT-Query-Q2": answered("AT-Query-Q2", answerSource="marshal"),
            "BC-Main-Q1": answered("BC-Main-Q1", answerSource="marshal"),
            "AT-Query-Q3": answered("AT-Query-Q3"),
        }
        got = self.run_page(
            questions,
            """await T.click("Atlas");
               await T.click("Marshal's calls (2)");
               await T.click("Lock all shown (2)"); const asked = Object.keys(store.locks).length;
               await T.click("Cancel"); const cancelled = Object.keys(store.locks).length;
               await T.click("Lock all shown (2)"); await T.click("Yes, lock these 2");
               return [asked, cancelled];""",
        )
        self.assertEqual(got, [0, 0])
        self.assertEqual(sorted(self.store["locks"]), ["AT-Query-Q1", "AT-Query-Q2"])

    def test_archive_takes_an_answer_off_the_list_and_can_be_undone(self) -> None:
        # Without it there is no way to tell which answers were already set aside.
        got = self.run_page(
            {
                "AT-Query-Q1": answered("AT-Query-Q1"),
                "AT-Query-Q2": answered("AT-Query-Q2"),
            },
            """await T.click("Your answers (2)");
               await T.click("Archive", T.card("AT-Query-Q1"));
               const left = T.ids(); await T.click("Show archived");
               const shown = T.ids(T.region("Archived")), words = T.text(T.card("AT-Query-Q1")).toLowerCase();
               const can = ["Lock", "Change answer", "Archive"].filter((b) => T.has(b, T.card("AT-Query-Q1")));
               await T.click("Back to review", T.card("AT-Query-Q1"));
               return [left, shown, words, can, T.ids(T.region("To review")), T.ids(T.region("Archived"))];""",
        )
        self.assertEqual(got[0], ["AT-Query-Q2"])
        self.assertEqual(got[1], ["AT-Query-Q1"])
        self.assertIn("archived", got[2])
        self.assertEqual(got[3], [])
        self.assertEqual(got[4:], [["AT-Query-Q1", "AT-Query-Q2"], []])
        self.assert_signed()
        self.assertEqual(
            [d.get("state") for d in self.records["locks"].values()],
            ["archived", "open"],
        )
        self.assertEqual(self.records["answers"], {})

    def test_the_file_and_the_records_both_tell_what_is_archived(self) -> None:
        review = {"state": "archived", "key": "2026-12-17T01:00:00.000Z~1a2b3c4d"}
        base = {"answer": "a", "source": "board", "answeredAt": "2026-12-16T20:00:00Z"}
        for name, over, lock, where in (
            ("file says archived", {"review": review}, None, "Archived"),
            (
                "undone since",
                {"review": review},
                {**base, "at": "2026-12-17T02:00:00.000Z", "state": "open"},
                "To review",
            ),
            (
                "archive of an older answer",
                {"answer": "b"},
                {**base, "at": "2026-12-17T02:00:00.000Z", "state": "archived"},
                "To review",
            ),
            (
                "a lock as saved before there was an archive",
                {"review": review},
                {**base, "at": "2026-12-17T02:00:00.000Z"},
                "Locked and closed",
            ),
        ):
            with self.subTest(name):
                got = self.run_page(
                    {"AT-Query-Q1": answered("AT-Query-Q1", **over)},
                    f"""await T.type("Search", "at-query"); return T.ids(T.region("{where}"));""",
                    locks={"AT-Query-Q1": lock} if lock else None,
                )
                self.assertEqual(got, ["AT-Query-Q1"])

    def test_of_two_reviews_of_the_same_moment_the_greater_name_counts(self) -> None:
        # Two tabs; the sync picks the same one (test_board_sync.py).
        base = {"answer": "a", "source": "board", "answeredAt": "2026-12-16T20:00:00Z"}
        both = {}
        for state in ("archived", "open"):
            data = {**base, "at": "2026-12-17T02:00:00.000Z", "state": state}
            name = f"AT-Query-Q1~{bs.checksum('locks', 'AT-Query-Q1', data)}"
            both[name] = {**data, "taken": False}
        want = "Archived" if both[max(both)]["state"] == "archived" else "To review"
        for order in (sorted(both), sorted(both, reverse=True)):
            got = self.run_page(
                {"AT-Query-Q1": answered("AT-Query-Q1")},
                f"""await T.type("Search", "at-query"); return T.ids(T.region("{want}"));""",
                locks={name: both[name] for name in order},
                old=True,
            )
            self.assertEqual(got, ["AT-Query-Q1"])

    def test_archive_all_shown_clears_one_group_after_a_second_tap(self) -> None:
        questions = {f"AT-Query-Q{n}": answered(f"AT-Query-Q{n}") for n in (1, 2, 3)}
        questions["AT-Query-Q4"] = answered("AT-Query-Q4", answerSource="marshal")
        got = self.run_page(
            questions,
            """await T.click("Your answers (3)");
               await T.click("Lock", T.card("AT-Query-Q1"));
               await T.click("Archive all shown (2)"); const asked = writes.length;
               await T.click("Yes, archive these 2");
               return [asked, T.has("Your answers (0)"), T.has("Marshal's calls (1)")];""",
        )
        self.assertEqual(got, [1, True, True])
        states = {k: d.get("state") for k, d in self.store["locks"].items()}
        self.assertEqual(
            states,
            {
                "AT-Query-Q1": None,
                "AT-Query-Q2": "archived",
                "AT-Query-Q3": "archived",
            },
        )

    def test_he_can_overturn_a_marshals_call_until_it_is_locked(self) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": answered("AT-Query-Q1", answerSource="marshal"),
                "AT-Query-Q2": answered(
                    "AT-Query-Q2",
                    answerSource="marshal",
                    lockedAt="2026-12-17T01:00:00Z",
                ),
            },
            """await T.click("Marshal's calls (1)");
               await T.click("Change answer", T.card("AT-Query-Q1"));
               await T.click("Index two", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));
               await T.click("Your answers (1)");
               const mine = T.text(T.card("AT-Query-Q1"));
               await T.click("Lock", T.card("AT-Query-Q1"));
               await T.click("Show locked and closed");
               return [mine, T.has("Change answer", T.card("AT-Query-Q2"))];""",
        )
        answer = self.store["answers"]["AT-Query-Q1"]
        self.assertEqual(answer["choice"], "b")
        self.assertIn("b (Index two)", got[0])
        self.assertIn("not sent yet", got[0].lower())
        self.assertFalse(got[1])
        lock = self.store["locks"]["AT-Query-Q1"]
        self.assertEqual((lock["answer"], lock["answeredAt"]), ("b", answer["at"]))

    def test_locking_his_own_free_answer_matches_the_files_wording(self) -> None:
        self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.click("Your answers (1)"); await T.click("Lock", T.card("AT-Query-Q1"));""",
            answers={
                "AT-Query-Q1": {
                    "choice": "",
                    "note": "neither",
                    "at": "2026-12-17T19:00:00Z",
                }
            },
        )
        lock = self.store["locks"]["AT-Query-Q1"]
        self.assertEqual(
            (lock["answer"], lock["answeredAt"]), ("own answer", "2026-12-17T19:00:00Z")
        )

    def test_a_lock_for_an_older_answer_does_not_hide_the_new_one(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1", answer="b")},
            """await T.click("Your answers (1)"); return T.text(T.card("AT-Query-Q1"));""",
            locks={
                "AT-Query-Q1": {
                    "answer": "a",
                    "answeredAt": "2026-12-15T20:00:00Z",
                    "at": "2026-12-15T21:00:00Z",
                }
            },
        )
        self.assertIn("not locked", got.lower())

    def test_a_changed_answer_is_dated_after_the_one_it_replaces(self) -> None:
        # The phone's clock runs behind the server's: the sync keeps the later answer.
        self.run_page(
            {"AT-Query-Q1": answered("AT-Query-Q1", answeredAt="2026-12-17T20:30:00Z")},
            """await T.click("Your answers (1)");
               await T.click("Change answer", T.card("AT-Query-Q1"));
               await T.click("Index two", T.card("AT-Query-Q1"));
               await T.click("Save answer", T.card("AT-Query-Q1"));""",
        )
        self.assertGreater(
            self.store["answers"]["AT-Query-Q1"]["at"], "2026-12-17T20:30:00Z"
        )

    def test_a_done_question_can_be_locked_but_not_changed(self) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": answered(
                    "AT-Query-Q1", status="done", doneNote="landed in #1"
                )
            },
            """await T.click("Your answers (1)"); const c = T.card("AT-Query-Q1");
               return [T.has("Change answer", c), T.has("Lock", c)];""",
        )
        self.assertEqual(got, [False, True])

    # --- settings and the rules feature (off in the public plugin) ---

    def test_the_settings_name_the_owner_the_projects_and_their_order(self) -> None:
        settings = {
            "owner": "Sam",
            "timezone": "Asia/Tokyo",
            "projects": [
                {"code": "BC", "name": "Beacon"},
                {"code": "AT", "name": "Atlas"},
            ],
            "lastSessions": ["BC-Roadmap"],
        }
        questions = {
            "AT-Query-Q1": question("AT-Query-Q1"),
            "BC-Roadmap-Q1": question("BC-Roadmap-Q1"),
            "BC-Main-Q1": question("BC-Main-Q1"),
            "ZZ-Other-Q1": question(
                "ZZ-Other-Q1"
            ),  # not in the settings: last, by its code
        }
        got = self.run_page(
            questions,
            """const today = T.ids(T.region("Today")), bar = T.text(document.getElementById("bar"));
               const tree = [...T.region("By session").querySelectorAll(".project-h")].map((h) => h.innerText);
               await T.click("How it works"); const help = document.body.innerText;
               return [document.title, today, bar, tree, help];""",
            settings=settings,
        )
        title, today, bar, tree, help_text = got
        self.assertEqual(title, "Sam's Decision Board")
        # Project order from the settings; within Beacon, the "last" session line sorts last.
        self.assertEqual(
            today, ["BC-Main-Q1", "BC-Roadmap-Q1", "AT-Query-Q1", "ZZ-Other-Q1"]
        )
        self.assertLess(bar.index("Beacon"), bar.index("Atlas"))
        self.assertIn("ZZ", bar)
        self.assertEqual(tree, ["Beacon", "Atlas", "ZZ"])
        self.assertIn("by project (Beacon, Atlas, then the rest)", help_text)

    def test_today_follows_the_owners_time_zone(self) -> None:
        # 20:00 UTC on Dec 17 is already Dec 18 in Tokyo: a question asked Dec 11 is out of the window.
        questions = {"AT-Query-Q1": question("AT-Query-Q1", asked="2026-12-11")}
        for zone, opened in (("America/New_York", "0.1"), ("Asia/Tokyo", "0.0")):
            with self.subTest(zone=zone):
                got = self.run_page(
                    questions,
                    'return T.text(T.region("Flow"));',
                    settings={**SETTINGS, "timezone": zone},
                )
                self.assertIn("Opened per day: " + opened, got)

    def test_settings_that_do_not_load_are_said_and_nothing_can_be_saved(self) -> None:
        for settings, delay in (
            (SETTINGS, {"settings": None}),
            ({**SETTINGS, "timezone": "Mars/Base"}, None),
        ):
            with self.subTest(delay=delay):
                got = self.run_page(
                    {"AT-Query-Q1": question("AT-Query-Q1")},
                    """return [T.text(document.getElementById("status")), T.text(T.region("Summary")),
                               T.has("Save answer")];""",
                    settings=settings,
                    delay=delay,
                )
                self.assertIn("settings could not be loaded", got[0])
                self.assertFalse(got[1])
                self.assertEqual(self.records["answers"], {})

    def test_the_page_runs_with_no_rule_data_and_says_nothing_about_rules(self) -> None:
        lock = "2026-12-17T01:00:00Z"
        questions = {
            "AT-Query-Q1": question("AT-Query-Q1"),
            "AT-Query-Q2": answered("AT-Query-Q2"),
            "AT-Query-Q3": answered("AT-Query-Q3", lockedAt=lock),
        }
        got = self.run_page(
            questions,
            """const views = [document.body.innerText];
               await T.click("Your answers (1)"); await T.click("Show archived");
               await T.click("Show locked and closed"); views.push(document.body.innerText);
               await T.click("Lock", T.card("AT-Query-Q2")); views.push(document.body.innerText);
               await T.click("How it works"); views.push(document.body.innerText);
               return [views, !!T.region("Proposed rules")];""",
        )
        views, rule_region = got
        for text in views:
            self.assertIsNone(re.search(r"\brules?\b", text, re.I), text)
        self.assertFalse(rule_region)
        [lock_record] = self.records["locks"].values()
        self.assertEqual(
            set(lock_record), {"answer", "source", "answeredAt", "at", "taken"}
        )

    def test_rule_data_left_in_a_question_is_not_shown(self) -> None:
        stale = answered(
            "AT-Query-Q1",
            lockedAt="2026-12-17T01:00:00Z",
            proposal='Build no backfills. Why: "No customers yet."',
        )
        hint = question("AT-Query-Q2", rule={"id": "AT-R001", "predicts": "b"})
        got = self.run_page(
            {"AT-Query-Q1": stale, "AT-Query-Q2": hint},
            """await T.click("Show locked and closed");
               return [document.body.innerText, T.has("Adopt"), T.has("Reject")];""",
        )
        self.assertNotIn("AT-R001", got[0])
        self.assertNotIn("backfills", got[0])
        self.assertNotIn("proposed rule", got[0].lower())
        self.assertEqual(got[1:], [False, False])

    # --- every status in words, help, safety ---

    def test_every_status_is_written_in_words_on_its_card(self) -> None:
        lock = "2026-12-17T01:00:00Z"
        questions = {
            "AT-A-Q1": question("AT-A-Q1"),
            "AT-A-Q2": question("AT-A-Q2", blocker=True),
            "AT-A-Q3": answered("AT-A-Q3", relayedAt=None, relayedBy=None),
            "AT-A-Q4": answered("AT-A-Q4"),
            "AT-A-Q5": answered("AT-A-Q5", answerSource="marshal"),
            "AT-A-Q6": answered("AT-A-Q6", status="done", doneNote="x", lockedAt=lock),
            "AT-A-Q7": question("AT-A-Q7", status="withdrawn", answerNote="moot"),
            "AT-A-Q8": answered("AT-A-Q8", lockedAt=lock),
        }
        got = self.run_page(
            questions,
            """await T.type("Search", "at-a");
               return Object.fromEntries(T.ids().map((id) => [id, T.text(T.card(id)).toLowerCase()]));""",
        )
        for qid, words in {
            "AT-A-Q1": ["open"],
            "AT-A-Q2": ["open", "blocks work"],
            "AT-A-Q3": ["answered, not sent yet", "your answer", "not locked"],
            "AT-A-Q4": ["sent to session", "your answer", "not locked"],
            "AT-A-Q5": ["sent to session", "marshal's call", "not locked"],
            "AT-A-Q6": ["done", "your answer", "locked"],
            "AT-A-Q7": ["withdrawn"],
            "AT-A-Q8": ["sent to session", "locked"],
        }.items():
            for word in words:
                with self.subTest(qid=qid, word=word):
                    self.assertIn(word, got[qid])
        for qid in ("AT-A-Q6", "AT-A-Q8"):
            self.assertNotIn("not locked", got[qid])

    def test_how_it_works_explains_the_card_and_the_lock(self) -> None:
        got = self.run_page(
            {"AT-Query-Q1": question("AT-Query-Q1")},
            """await T.click("How it works"); const help = document.body.innerText;
               const hidden = T.ids(); await T.click("Questions"); return [help, hidden, T.ids()];""",
        )
        self.assertIn("recommended", got[0].lower())
        self.assertIn("nothing locks by itself", got[0].lower())
        self.assertEqual(got[1:], [[], ["AT-Query-Q1"]])

    def test_question_text_is_never_run_as_markup(self) -> None:
        got = self.run_page(
            {
                "AT-Query-Q1": question(
                    "AT-Query-Q1", title="<img src=x onerror=\"errors.push('ran')\">"
                )
            },
            """await T.type("Answer the numbered cards", "1a");
               return [T.text(T.card("AT-Query-Q1")), document.querySelectorAll("img").length];""",
        )
        self.assertIn("<img", got[0])
        self.assertEqual(got[1], 0)


if __name__ == "__main__":
    unittest.main()
