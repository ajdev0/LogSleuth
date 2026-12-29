from logsleuth.issues import (
    MAX_MEASURES,
    Issue,
    build_issues,
    merge_shared_requests,
    normalize,
)
from logsleuth.prompt import format_issue


def test_normalize_collapses_tokens_and_request_ids():
    assert normalize("req=r-1c80317f user=<email:2568b9573c>") == "req=<req> user=<email>"


def test_similar_lines_become_one_issue():
    rows = [
        (None, "api", "ERROR", "DB timeout after 5000ms on orders.insert"),
        (None, "api", "ERROR", "DB timeout after 3000ms on orders.insert"),
        (None, "api", "ERROR", "DB timeout after 4500ms on orders.insert"),
        (None, "disk", "ERROR", "Disk full on volume data"),
    ]
    issues = build_issues(rows)
    assert len(issues) == 2
    assert issues[0].count == 3
    assert "<*>" in issues[0].template  # the varying number became a wildcard

def test_different_people_same_problem_is_one_issue():
    rows = []
    for i in range(5):
        msg = f"POST /api/checkout 500 req=r-0000000{i} user=<email:{i}aaaaaaaaa>"
        rows.append((None, "gw", "ERROR", msg))
    assert len(build_issues(rows)) == 1

def _rows(service, message, rids, level="ERROR"):
    return [(None, service, level, message, rid) for rid in rids]


def test_same_requests_fold_into_the_more_descriptive_issue():
    rids = [f"r-{n:08x}" for n in range(6)]
    rows = (_rows("gateway", "POST /api/auth/verify 503 req=r-1 user=<email:aaaaaaaaaa>", rids)
            + _rows("auth", "SMS gateway returned 503", rids)
            + _rows("maps", "Directions quota exceeded", ["r-90000000", "r-90000001"]))
    kept = merge_shared_requests(build_issues(rows))
    assert [i.template for i in kept] == ["SMS gateway returned 503", "Directions quota exceeded"]
    assert [d.services for d in kept[0].also_seen_in] == [{"gateway"}]
    assert kept[0].examples[0] == (None, "auth", "ERROR", "SMS gateway returned 503")


def test_issues_sharing_few_requests_stay_separate():
    rows = (_rows("auth", "SMS gateway returned 503", ["r-1", "r-2", "r-3", "r-4"])
            + _rows("search", "Index refresh skipped", ["r-4", "r-5", "r-6"]))
    assert len(merge_shared_requests(build_issues(rows))) == 2


def test_issues_without_request_ids_are_never_merged():
    rows = [(None, "a", "ERROR", "Disk full"), (None, "b", "ERROR", "Cache miss")]
    assert len(merge_shared_requests(build_issues(rows))) == 2


def test_ranges_cover_every_line_not_only_the_examples():
    rows = [(None, "scheduler", "WARN", f"Job cleanup took {s}s, expected under 30s")
            for s in (52, 60, 90, 40, 55)]
    [issue] = build_issues(rows)
    assert issue.ranges == ["took 40s-90s"]  # the fixed 30s isn't a range
    assert issue.with_ranges(rows[0][3]) == "Job cleanup took 40s-90s, expected under 30s"
    assert "across all 5 lines: took 40s-90s" in format_issue(issue)


def test_values_missing_from_some_lines_are_not_given_as_a_range():
    issue = Issue("x", "WARN", count=3)
    for message in ("took 5s", "took 9s", "took too long"):
        issue.add_measures(message)
    assert issue.ranges == []


def test_measures_stay_bounded():
    issue = Issue("x", "WARN", count=100)
    for i in range(100):
        issue.add_measures(f"step{i} {i}ms")
    assert len(issue.measures) == MAX_MEASURES
