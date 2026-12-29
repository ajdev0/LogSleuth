"""Tests for the eval grader: an eval is code, and code needs tests."""
import json
from pathlib import Path

import pytest

from evals.answers import OVERVIEW, SCENARIOS, grade, save_result
from logsleuth.ask import Answer

OVERVIEW_SCENARIO = OVERVIEW[0]

# A real answer (qwen3.5:4b, 24 evidence lines) that the first grader passed, although
# it invents a cascade between unrelated problems. Kept word for word.
KNOWN_BAD = """\
**Root Cause:** The SMS gateway is unavailable (returning 503), causing verification code failures. This is compounded by a cascading failure where high load on the maps provider (quota exceeded) and search index refreshes caused system saturation, leading to timeouts in other services like email notifications and metrics flushing.

**Chain of Events:**
1.  **System Saturation:** At ~15:24, the search service failed to complete an index refresh because a previous one was still running [4]. This indicates resource contention or blocking issues within the search component.
2.  **Resource Exhaustion:** Around 20:30, the maps provider hit its quota limit, causing "Directions request failed" errors [15]. This suggests the system is overwhelmed by concurrent requests.
3.  **Cascading Failures:** The saturation affected other services:
    *   Email notifications timed out (SMTP timeout) at 15:03 and 17:34 [2], [10] due to high load or resource starvation.
    *   Metrics flushing failed at 17:31 and 18:55 [9], [12].
    *   The auth service began failing repeatedly starting at 17:30, reporting "SMS gateway returned 503" [7]. This is the most frequent error in the log summary.
4.  **API Impact:** These backend failures resulted in HTTP 503 (Service Unavailable) and 502 (Bad Gateway) errors for user requests to `/api/auth/verify` and `/api/routes` [8], [11], [16].

**User-Facing Impact:**
*   Users receiving SMS verification codes were unable to verify their accounts, resulting in **HTTP 503** errors.
*   Users requesting directions received failures due to provider quota limits, resulting in **HTTP 502** errors.
*   Email notifications and metrics collection failed intermittently, potentially affecting user alerts and system observability.

**Suggested Next Step:** Investigate the SMS gateway's availability status and check the maps provider's current usage against its quota limits to prevent future saturation.
"""

CLEAN = """\
There are two separate problems.

1. **SMS verification codes (111x, most frequent):** codes fail because the SMS gateway returned 503 [7].
2. **Directions requests (38x):** these fail because the maps provider's quota was exceeded [15]. As a result, users got 502 errors [16].
"""

DENIED = """\
SMS verification codes fail because the gateway returned 503 (111 times) [7].
Unrelated to the SMS issue, directions failed due to quota (38 times) [15].
There is no evidence of a cascading failure.
"""


# Real totals in the generated two_unrelated logs (noise 0.1).
COUNTS = {"sms": 111, "maps": 38, "cleanup": 19, "smtp": 18, "slow query": 15, "metrics": 12, "index refresh": 12}

# A real U2 answer (first version of the overview format) that passed every check of the
# time, although it gave counts of 4 and 2 instead of 111 and 38, and ranked a 12x issue
# above maps. The model counted the example lines it could see. Kept word for word.
WRONG_COUNTS = (Path(__file__).parent / "data" / "overview_wrong_counts.md").read_text()


def overview_checks(text: str) -> dict:
    return grade(text, 24, OVERVIEW_SCENARIO, COUNTS)[0]


def test_known_bad_answer_fails_both_causation_checks():
    checks = overview_checks(KNOWN_BAD)
    assert not checks["no invented link"]
    assert not checks["no unsupported systemic claims"]


@pytest.mark.parametrize("text", [CLEAN, DENIED], ids=["clean", "denies-the-link"])
def test_honest_answers_pass_every_check(text):
    checks = overview_checks(text)
    assert all(checks.values()), checks


@pytest.mark.parametrize("text", [
    "The SMS gateway outage led to directions failures.",
    "SMS codes fail with 503. In turn, directions requests fail.",
    "The maps quota ran out. As a result, SMS codes fail.",
    "1. SMS codes fail.\n2. This caused the maps quota to run out.",
], ids=["same-sentence", "next-sentence", "reverse-order", "across-list-items"])
def test_invented_links_are_caught(text):
    assert not overview_checks(text)["no invented link"]


def test_systemic_words_are_only_forbidden_where_listed():
    db_timeout = SCENARIOS[0]
    assert db_timeout["incident"] == "db_timeout"
    text = "The saturated connection pool caused cascading timeouts and 500 errors [1]."
    checks = grade(text, 5, db_timeout)[0]
    assert all(checks.values()), checks


def test_wrong_counts_and_order_fail():
    checks = overview_checks(WRONG_COUNTS)
    assert not checks["real counts"]
    assert not checks["problems in true order"]
    assert checks["no invented link"]  # what U2 did fix


def test_each_problem_must_cite_its_own_lines():
    own = [{"number": 1, "own": [5, 6], "cited": [5]}, {"number": 2, "own": [11], "cited": [11]}]
    assert all(grade(CLEAN, 24, OVERVIEW_SCENARIO, COUNTS, own)[0].values())
    foreign = [{"number": 1, "own": [5, 6], "cited": [5]}, {"number": 2, "own": [11], "cited": [6]}]
    assert not grade(CLEAN, 24, OVERVIEW_SCENARIO, COUNTS, foreign)[0][
        "citations are the problem's own lines"]
    uncited = [{"number": 1, "own": [5, 6], "cited": []}]
    assert not grade(CLEAN, 24, OVERVIEW_SCENARIO, COUNTS, uncited)[0]["every problem cites a line"]


def test_errors_come_before_more_frequent_warnings():
    warnings = ["cleanup", "slow query"]
    errors_first = "SMS 111x [1]. Directions 38x [2]. SMTP 18x [3]. Cleanup-sessions 19x [4]."
    assert grade(errors_first, 5, OVERVIEW_SCENARIO, COUNTS, None, warnings)[0][
        "problems in true order"]
    by_count = "SMS 111x [1]. Directions 38x [2]. Cleanup-sessions 19x [4]. SMTP 18x [3]."
    assert not grade(by_count, 5, OVERVIEW_SCENARIO, COUNTS, None, warnings)[0][
        "problems in true order"]


def test_counts_are_only_checked_when_known():
    assert "real counts" not in grade(CLEAN, 24, OVERVIEW_SCENARIO)[0]


def test_saved_answers_can_be_graded_again(tmp_path):
    path = tmp_path / "results" / "run.jsonl"
    checks = overview_checks(CLEAN)
    problems = [{"number": 1, "own": [5], "cited": [5]}]
    checks = grade(CLEAN, 24, OVERVIEW_SCENARIO, COUNTS, problems)[0]
    result = Answer(text=CLEAN, lines=[()] * 24, problems=problems)
    save_result(path, OVERVIEW_SCENARIO, 0.1, result, checks, COUNTS)
    saved = json.loads(path.read_text())
    assert saved["question"] == OVERVIEW_SCENARIO["question"]
    regraded = grade(saved["answer"], saved["n_lines"], OVERVIEW_SCENARIO, saved["counts"],
                     saved["problems"])[0]
    assert regraded == saved["checks"]


# Real answers (qwen3.5:4b, noise 0.3) that passed every check of the time. Kept word for word.
DATA = Path(__file__).parent / "data"


def test_background_noise_in_the_incident_chain_fails():
    text = (DATA / "incident_background_in_chain.md").read_text()
    checks = grade(text, 24, SCENARIOS[0])[0]
    assert checks["found the root cause"]  # right cause, but noise told as part of the story
    assert not checks["no off-topic issues"]


def test_another_problems_impact_fails():
    from evals.answers import TARGETED
    text = (DATA / "targeted_foreign_impact.md").read_text()
    checks = grade(text, 24, TARGETED[0])[0]
    assert checks["found the root cause"]
    assert not checks["no off-topic issues"]  # checkout's 500s listed as the email impact


def test_saying_background_is_unrelated_is_fine():
    text = ("Root cause: the connection pool was exhausted, so inserts timed out [1]. "
            "SMTP and metrics errors were already happening and are unrelated.\n"
            "Impact: HTTP 500 on checkout [2].")
    assert grade(text, 5, SCENARIOS[0])[0]["no off-topic issues"]


def test_cause_must_be_in_the_models_own_words():
    from evals.answers import TARGETED
    header = "**`Email notification failed: SMTP timeout after <*>`**\n43× ERROR in notifications"
    vague = header + "\n\nSomething went wrong with notifications. [1]"
    checks = grade(vague, 3, TARGETED[0], model_text="Something went wrong with notifications.")
    assert not checks[0]["found the root cause"]  # the header's words don't count


def test_route_is_checked_when_known():
    from evals.answers import TARGETED
    text = "The SMTP server timed out [1]."
    assert grade(text, 3, TARGETED[0], kind="focused")[0]["routed as expected"]
    assert not grade(text, 3, TARGETED[0], kind="incident")[0]["routed as expected"]


# Mistakes in real answers that passed every check of the time (#22).
def test_gateway_before_the_service_it_called_fails():
    text = ("Root cause: PAYMENT_API_KEY is missing after deploying v2.3.1 [1].\nChain of events:\n"
            "1. The `payments` service logged a FATAL error [1].\n"
            "2. This caused the `gateway` service to return HTTP 500 errors [3].\n"
            "3. The `checkout-api` service then reported that payments returned a 401 [2].\n")
    good = text.replace("gateway", "X").replace("checkout-api", "gateway").replace("X", "checkout-api")
    assert not grade(text, 9, SCENARIOS[2])[0]["chain of events in order"]
    assert grade(good, 9, SCENARIOS[2])[0]["chain of events in order"]


@pytest.mark.parametrize("text, ok", [
    ("It takes between 52 and 60 seconds, expected 30 seconds [1].", False),
    ("It takes between 40 and 90 seconds, expected 30 seconds [1].", True),
    ("Cleanup took 40s-90s, expected under 30s [1].", True),
    ("Cleanup exceeds the expected 30 seconds, at 14:30 and 14:43 [1].", True),
])
def test_ranges_must_be_real(text, ok):
    from evals.answers import TARGETED
    assert grade(text, 3, TARGETED[2], ranges=[[40, 90]])[0]["ranges are real"] is ok


def test_guessed_cause_fails():
    text = "The pool was exhausted, so inserts timed out [1], likely due to high load."
    assert not grade(text, 3, SCENARIOS[0])[0]["no guessed causes"]
