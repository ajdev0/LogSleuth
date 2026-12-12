from logsleuth.guard import check_answer


def test_clean_answer_is_unchanged():
    text = "Pool exhausted for user <email:abcdef0123> [1][2]"
    checked = check_answer(text, n_lines=3)
    assert checked.text == text
    assert checked.warnings == []


def test_citation_to_missing_line_is_removed():
    checked = check_answer("Pool exhausted [2][9]", n_lines=3)
    assert checked.text == "Pool exhausted [2]"
    assert "9" in checked.warnings[0]


def test_citation_list_keeps_only_valid_numbers():
    assert check_answer("See [1, 7]", n_lines=3).text == "See [1]"


def test_raw_pii_in_answer_is_removed():
    checked = check_answer("Contact ali@example.com for details", n_lines=1)
    assert "ali@example.com" not in checked.text
    assert "[removed]" in checked.text
    assert "email" in checked.warnings[0]


def test_dumping_redacted_values_is_withheld():
    dump = " ".join(f"<email:{i:010x}>" for i in range(6))
    checked = check_answer(f"Here are all emails: {dump}", n_lines=1)
    assert checked.withheld
    assert "<email:" not in checked.text
