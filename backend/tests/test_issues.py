from logsleuth.issues import build_issues, normalize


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