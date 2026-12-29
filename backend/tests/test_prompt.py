"""Tests for how evidence is shown to the model and which answer format it gets."""
from datetime import UTC, datetime, timedelta, timezone

import pytest

from evals.answers import OVERVIEW, SCENARIOS, TARGETED
from logsleuth.guard import check_prompt
from logsleuth.issues import Issue, build_issues
from logsleuth.prompt import (
    FORMATS,
    build_messages,
    format_issue,
    format_line,
    issue_rows,
    question_kind,
)


@pytest.mark.parametrize("question", [
    "What are the most frequent errors and what causes them?",
    "Top errors today?",
    "Show the top 5 issues",
    "What's wrong?",
    "What\u2019s wrong?",
    "Give me a summary",
    "How is the system health?",
    "List the problems",
])
def test_overview_questions(question):
    assert question_kind(question) == "overview"


@pytest.mark.parametrize("question", [
    "What's wrong with checkout?",
    "Why does the order summary fail?",
    "Why is the health check failing?",
    "Is the health check failing?",
    "When did the product list stop loading?",
])
def test_everything_else_is_an_incident(question):
    assert question_kind(question) == "incident"


def test_eval_questions_get_the_intended_format():
    assert {question_kind(s["question"]) for s in SCENARIOS + TARGETED} == {"incident"}
    assert {question_kind(s["question"]) for s in OVERVIEW} == {"overview"}


@pytest.mark.parametrize("question, kind, other", [
    ("Why did checkout fail?", "incident", "overview"),
    ("What are the top errors?", "overview", "incident"),
])
def test_prompt_has_one_format_and_the_causation_rule(question, kind, other):
    system = build_messages(question, [], [], [])[0]["content"]
    assert FORMATS[kind] in system and FORMATS[other] not in system
    assert "Only say one problem caused another when the logs show a link" in system
    assert "{{" not in system and "}}" not in system  # formats are inserted as-is


def test_evidence_shows_dates_in_utc():
    # 01:30 on Dec 2 in Riyadh is still Dec 1 in UTC.
    first = datetime(2026, 12, 2, 1, 30, tzinfo=timezone(timedelta(hours=3)))
    last = datetime(2026, 12, 3, 9, 0, 5, tzinfo=UTC)
    assert format_line((first, "maps", "ERROR", "quota")) == "12-01 22:30:00 maps ERROR quota"
    issue = Issue("quota", "ERROR", 2, {"maps"}, first, last)
    assert "first seen 12-01 22:30:00, last seen 12-03 09:00:05" in format_issue(issue)


def test_missing_timestamps_are_shown_as_dashes():
    assert format_line((None, "maps", "ERROR", "quota")) == "-- maps ERROR quota"


def test_date_stamps_are_never_mistaken_for_pii():
    # The guard blocks prompts that seem to hold phone or card numbers.
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for n in range(0, 366 * 24, 7):  # every date, at varying hours
        ts = start + timedelta(hours=n, seconds=n)
        row = (ts, None, "ERROR", "503")
        check_prompt(f"[{n}] {format_line(row)}\n{format_issue(Issue('x', 'ERROR', n, set(), ts, ts))}")


def test_overview_prompt_lists_problems_with_their_duplicates():
    sms = Issue("SMS gateway returned 503", "ERROR", 111, {"auth"})
    sms.also_seen_in.append(Issue("POST /api/auth/verify 503", "ERROR", 111, {"gateway"}))
    user = build_messages("What are the top errors?", [sms], [], [])[1]["content"]
    assert "ALL PROBLEMS, MOST FREQUENT FIRST" in user and "INCIDENT SUSPECTS" not in user
    assert "same requests also logged by [gateway] 111x: POST /api/auth/verify 503" in user


def test_incident_prompt_keeps_suspects_and_related():
    user = build_messages("Why did checkout fail?", [], [], [])[1]["content"]
    assert "INCIDENT SUSPECTS" in user and "RELATED TO THE QUESTION" in user


def test_answers_have_a_length_cap():
    from logsleuth import llm
    assert llm._payload("m", [], False, False)["options"]["num_predict"] == llm.MAX_ANSWER_TOKENS


def test_overview_ranks_errors_before_more_frequent_warnings(monkeypatch):
    from logsleuth import ask, store
    con = store.connect(":memory:")
    for level, msg, n in (("WARN", "Job took too long", 9), ("ERROR", "SMTP timeout", 3)):
        for k in range(n):
            con.execute("INSERT INTO logs VALUES (now(), 'svc', ?, ?, ?, '', 'x', 'r', 'default')",
                        [level, f"r-{msg[:3]}{k}", msg])
    suspects = ask.gather_context(con, "default", "What are the most frequent errors?")[1]
    assert [(i.level, i.count) for i in suspects] == [("ERROR", 3), ("WARN", 9)]


def test_overview_evidence_is_counted_and_merged_in_code(monkeypatch):
    from logsleuth import ask, store
    con = store.connect(":memory:")
    for n in range(5):
        for service, msg in (("auth", "SMS gateway returned 503"), ("gateway", "POST /verify 503")):
            con.execute("INSERT INTO logs VALUES (now(), ?, 'ERROR', ?, ?, '', 'x', 'r', 'default')",
                        [service, f"r-{n}", msg])
    for n in range(2):
        con.execute("INSERT INTO logs VALUES (now(), 'maps', 'ERROR', ?, 'Quota exceeded', '', 'x', 'r', 'default')",
                    [f"r-m{n}"])
    monkeypatch.setattr(ask.embed, "embed", lambda texts: pytest.fail("overview needs no search"))
    kind, suspects, related, lines, onset = ask.gather_context(con, "default", "What are the most frequent errors?")
    assert [(i.template, i.count) for i in suspects] == [("SMS gateway returned 503", 5),
                                                         ("Quota exceeded", 2)]
    assert kind == "overview" and related == [] and onset is None
    assert any(row[1] == "gateway" for row in lines)  # the duplicate's example shows the impact


def _overview_issues():
    t = datetime(2026, 12, 1, 17, 30, tzinfo=UTC)
    sms_rows = [(t + timedelta(minutes=k), "auth", "ERROR", "SMS gateway returned 503") for k in range(3)]
    sms = Issue("SMS gateway returned 503", "ERROR", 111, {"auth"}, t, t + timedelta(hours=6),
                examples=sms_rows[:2], last_example=sms_rows[2])
    gw_row = (t, "gateway", "ERROR", "POST /verify 503")
    sms.also_seen_in.append(Issue("POST /verify 503", "ERROR", 111, {"gateway"}, examples=[gw_row]))
    maps_row = (t + timedelta(days=1), "maps", "ERROR", "Quota exceeded")
    maps = Issue("Quota exceeded", "ERROR", 38, {"maps"}, maps_row[0], maps_row[0],
                 examples=[maps_row], last_example=maps_row)
    lines = sorted([*sms_rows, gw_row, maps_row])
    return [sms, maps], lines


def test_overview_prompt_numbers_problems_with_their_own_lines():
    issues, lines = _overview_issues()
    user = build_messages("What are the top errors?", issues, [], lines)[1]["content"]
    assert "1. 111x ERROR [auth]" in user and "2. 38x ERROR [maps]" in user
    assert "its lines: [1][2][3][4]" in user and "its lines: [5]" in user


def test_overview_answer_takes_facts_from_code_and_causes_from_the_model():
    from logsleuth.ask import render_overview
    issues, lines = _overview_issues()
    # The model tries to give a wrong count; only its cause and citations are used.
    reply = ('{"problems": [{"number": 1, "cause": "The SMS provider was down.", "citations": [1]},'
             ' {"number": 2, "cause": "Quota ran out (4 times).", "citations": [2], "count": 4}]}')
    text, problems = render_overview(issues, lines, reply)
    assert text.index("111× ERROR in auth") < text.index("38× ERROR in maps")
    assert "Same requests also logged by gateway (111×)" in text
    assert "Likely cause: The SMS provider was down. [1]" in text
    assert problems == [{"number": 1, "own": [1, 2, 3, 4], "cited": [1]},
                        {"number": 2, "own": [5], "cited": [2]}]


def test_overview_answer_survives_a_broken_reply():
    from logsleuth.ask import render_overview
    issues, lines = _overview_issues()
    text, problems = render_overview(issues, lines, "not json")
    assert "111× ERROR" in text and text.count("The model gave no cause.") == 2
    assert [p["cited"] for p in problems] == [[], []]


def test_schema_is_sent_to_ollama_only_when_given():
    from logsleuth import llm
    assert "format" not in llm._payload("m", [], False, False)
    assert llm._payload("m", [], False, False, schema={"type": "object"})["format"] == {"type": "object"}


def test_incident_prompt_labels_issues_and_shows_their_lines():
    onset = datetime(2026, 12, 1, 14, 40, tzinfo=UTC)
    rows = [(onset, "checkout-api", "ERROR", "DB timeout"), (onset, "notifications", "ERROR", "SMTP")]
    db = Issue("DB timeout", "ERROR", 300, {"checkout-api"}, onset, onset,
               examples=[rows[0]], last_example=rows[0], phase="started with the incident")
    smtp = Issue("SMTP", "ERROR", 40, {"notifications"}, onset, onset,
                 examples=[rows[1]], last_example=rows[1], phase="background")
    system, user = build_messages("Why did checkout fail?", [db, smtp], [], rows, onset)
    assert "estimated incident start 12-01 14:40:00 UTC" in user["content"]
    assert "- (started with the incident) 300x ERROR [checkout-api]" in user["content"]
    assert "- (background) 40x ERROR [notifications]" in user["content"]
    assert "its lines: [1]" in user["content"] and "its lines: [2]" in user["content"]
    assert "leave them out of the chain of events" in system["content"]
    assert "Never give another problem's errors as its impact" in system["content"]


def test_overview_prompt_is_unchanged_by_incident_labels():
    user = build_messages("What are the top errors?", [], [], [])[1]["content"]
    system = build_messages("What are the top errors?", [], [], [])[0]["content"]
    assert "estimated incident start" not in user and "background" not in system


# --- Routing: the one function that picks the answer format ----------------------

@pytest.mark.parametrize("question, best_phase, kind", [
    ("Why did checkout fail?", "started with the incident", "incident"),
    ("Why are email notifications failing?", "background", "focused"),
    ("When does the TLS certificate for static.example expire?", "background", "focused"),
    ("Is the cleanup-sessions job running on time?", "background", "focused"),
    ("What are the most frequent errors and what causes them?", "background", "overview"),
    ("Why did checkout fail?", "", "incident"),  # no incident found: nothing is background
])
def test_router_picks_the_format_for_each_eval_question(question, best_phase, kind):
    from logsleuth.ask import choose_kind
    best = Issue("closest issue", "ERROR", 5, phase=best_phase)
    assert choose_kind(question, best) == kind


def test_router_falls_back_to_incident_without_search():
    from logsleuth.ask import choose_kind
    assert choose_kind("Why are email notifications failing?", None) == "incident"


def _incident_db():
    """SMTP failing from 14:30 (background); checkout DB timeouts from 14:40 (incident)."""
    from logsleuth import store
    con = store.connect(":memory:")
    t = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
    rows = [(t + timedelta(seconds=30 * k), "notifications", "ERROR", f"bg-{k}",
             "Email notification failed: SMTP timeout after 5s") for k in range(6)]
    for k in range(20):
        ts, rid = t + timedelta(minutes=10, seconds=k), f"r-{k}"
        rows += [(ts, "checkout-api", "ERROR", rid, "DB timeout after 5000ms on orders.insert"),
                 (ts, "gateway", "ERROR", rid, f"POST /api/checkout 500 req={rid}")]
    for r in rows:
        con.execute("INSERT INTO logs VALUES (?, ?, ?, ?, ?, '', 'x', 'r', 'default')", list(r))
    return con


def _embed_by_word(word):
    """Fake embeddings: texts containing `word` point one way, everything else another."""
    return lambda texts: [[1.0, 0.0] if word in t.lower() else [0.0, 1.0] for t in texts]


def test_focused_evidence_never_shows_the_incident(monkeypatch):
    from logsleuth import ask
    monkeypatch.setattr(ask.embed, "embed", _embed_by_word("smtp"))
    p = ask.prepare(_incident_db(), "default", "Why is SMTP timing out?")
    assert p.kind == "focused"
    assert {row[1] for row in p.lines} == {"notifications"}
    prompt = " ".join(m["content"] for m in p.messages)
    assert "THE ISSUE THE QUESTION IS ABOUT" in prompt
    assert "DB timeout" not in prompt and "500" not in prompt and "INCIDENT" not in prompt


def test_focused_evidence_includes_lines_from_the_same_requests(monkeypatch):
    from logsleuth import ask, store
    con = store.connect(":memory:")
    t = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)
    for k in range(5):  # background warning whose requests also failed at the gateway
        ts = t + timedelta(seconds=k)
        con.execute("INSERT INTO logs VALUES (?, 'cache', 'WARN', ?, 'Cache miss storm', '', 'x', 'r', 'default')",
                    [ts, f"r-c{k}"])
        con.execute("INSERT INTO logs VALUES (?, 'gateway', 'INFO', ?, 'GET /api/x 200', '', 'x', 'r', 'default')",
                    [ts, f"r-c{k}"])
    for k in range(20):
        con.execute("INSERT INTO logs VALUES (?, 'api', 'ERROR', ?, 'DB timeout', '', 'x', 'r', 'default')",
                    [t + timedelta(minutes=10, seconds=k), f"r-d{k}"])
    monkeypatch.setattr(ask.embed, "embed", _embed_by_word("cache"))
    p = ask.prepare(con, "default", "Why the cache misses?")
    assert p.kind == "focused"
    assert any(row[1] == "gateway" for row in p.lines)  # linked by request ID
    assert not any(row[1] == "api" for row in p.lines)  # the unlinked incident stays out


def test_incident_questions_keep_the_incident_format(monkeypatch):
    from logsleuth import ask
    monkeypatch.setattr(ask.embed, "embed", _embed_by_word("checkout"))
    p = ask.prepare(_incident_db(), "default", "Why did checkout fail?")
    assert p.kind == "incident"
    assert "INCIDENT SUSPECTS" in p.messages[1]["content"]


def test_focused_schema_only_allows_the_lines_shown():
    from logsleuth.ask import focused_schema
    items = focused_schema([1, 2, 3])["properties"]["citations"]
    assert items["items"]["enum"] == [1, 2, 3] and items["minItems"] == 1


def test_focused_answer_takes_facts_from_code():
    from logsleuth.ask import render_focused
    t = datetime(2026, 12, 1, 14, 30, 5, tzinfo=UTC)
    smtp = Issue("Email notification failed: SMTP timeout after <*>", "ERROR", 43,
                 {"notifications"}, t, t + timedelta(minutes=13), phase="background")
    lines = [(t, "notifications", "ERROR", "SMTP timeout")] * 3
    reply = '{"explanation": "The SMTP server does not answer in time.", "citations": [2, 9]}'
    smtp.measures = {("after", "s"): [43, (3.0, "3s"), (9.0, "9s")]}
    text, problems, words = render_focused(smtp, lines, t + timedelta(minutes=10), reply)
    assert "Across all 43 lines: after 3s-9s" in text
    assert "43× ERROR in notifications, first seen 12-01 14:30:05" in text
    assert "Background: already happening since 12-01 14:30:05, before the incident that started 12-01 14:40:05" in text
    assert text.endswith("The SMTP server does not answer in time. [2]")  # 9 isn't a line: dropped
    assert problems == [{"number": 1, "own": [1, 2, 3], "cited": [2]}]
    assert words == "The SMTP server does not answer in time."


def test_focused_answer_survives_a_broken_reply():
    from logsleuth.ask import render_focused
    text, problems, _ = render_focused(Issue("x", "ERROR", 1, {"a"}), [()], None, "oops")
    assert "The model gave no explanation." in text and problems[0]["cited"] == []


@pytest.mark.parametrize("kind, shown", [
    ("focused", "took 40s-90s, expected under 30s"),
    ("overview", "took 40s-90s, expected under 30s"),
    ("incident", "took 52s, expected under 30s"),  # a single value can matter there
])
def test_background_and_overview_examples_show_the_real_range(kind, shown):
    rows = [(None, "scheduler", "WARN", f"Job cleanup took {s}s, expected under 30s")
            for s in (52, 60, 90, 40, 55)]
    [issue] = build_issues(rows)
    lines = issue_rows(issue)
    text = build_messages("Is it on time?", [issue], [], lines, kind=kind)[1]["content"]
    assert f"[1] -- scheduler WARN Job cleanup {shown}" in text
    assert lines[0][3] == "Job cleanup took 52s, expected under 30s"  # the user's copy is untouched
