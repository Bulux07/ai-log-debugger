from analyzer import split_text
from log_parser import collapse_repeats, parse_text, select_relevant


# ---------- collapse_repeats ----------


def test_collapse_empty_list():
    assert collapse_repeats([]) == []


def test_collapse_leaves_unique_lines_alone():
    assert collapse_repeats(["a", "b", "c"]) == ["a", "b", "c"]


def test_collapse_merges_consecutive_repeats():
    assert collapse_repeats(["a", "a", "a", "b"]) == ["a  [repeated 3x]", "b"]


def test_collapse_merges_repeats_at_the_end():
    # The last run is written after the loop, so it needs its own test.
    assert collapse_repeats(["a", "b", "b"]) == ["a", "b  [repeated 2x]"]


def test_collapse_does_not_merge_separated_repeats():
    assert collapse_repeats(["a", "b", "a"]) == ["a", "b", "a"]


# ---------- select_relevant ----------


def make_lines(n):
    return [f"line {i}" for i in range(n)]


def test_select_returns_nothing_when_no_error_words():
    assert select_relevant(make_lines(10)) == []


def test_select_keeps_three_lines_of_context_each_side():
    lines = make_lines(20)
    lines[10] = "ERROR something broke"
    result = select_relevant(lines)
    assert result == lines[7:14]  # 3 before, the error, 3 after


def test_select_context_stops_at_start_and_end_of_file():
    lines = make_lines(5)
    lines[0] = "fatal crash"
    lines[4] = "Traceback (most recent call last)"
    assert select_relevant(lines) == lines  # windows clamp, nothing out of range


def test_select_does_not_repeat_overlapping_context():
    lines = make_lines(12)
    lines[4] = "error one"
    lines[6] = "error two"
    result = select_relevant(lines)
    assert len(result) == len(set(result))
    assert result == lines[1:10]


def test_select_matches_keywords_case_insensitively():
    assert select_relevant(["a TIMEOUT happened"], context=0) == ["a TIMEOUT happened"]


def test_select_respects_custom_context():
    lines = make_lines(10)
    lines[5] = "exception raised"
    assert select_relevant(lines, context=1) == lines[4:7]


# ---------- parse_text ----------


def test_parse_text_uses_everything_when_no_errors_found():
    raw = "all good\nstill good"
    assert parse_text(raw) == "all good\nstill good"


def test_parse_text_keeps_only_error_context():
    lines = [f"info {i}" for i in range(30)]
    lines[15] = "database error: connection refused"
    result = parse_text("\n".join(lines))
    assert "database error" in result
    assert "info 0" not in result
    assert "info 29" not in result


def test_parse_text_collapses_repeats_before_selecting():
    raw = "\n".join(["ERROR disk full"] * 50)
    assert parse_text(raw) == "ERROR disk full  [repeated 50x]"


def test_parse_text_keeps_the_end_when_too_long():
    raw = "\n".join(f"line {i:04d}" for i in range(100))  # no error words
    result = parse_text(raw, max_chars=50)
    assert len(result) == 50
    assert result.endswith("line 0099")


def test_parse_text_empty_input():
    assert parse_text("") == ""


# ---------- split_text ----------


def test_split_empty_text_returns_empty_list():
    # Regression test: this used to return None instead of [].
    assert split_text("") == []


def test_split_short_text_is_one_chunk():
    assert split_text("a\nb\nc\n") == ["a\nb\nc\n"]


def test_split_breaks_on_line_boundaries_and_loses_nothing():
    text = "".join(f"line {i}\n" for i in range(100))
    chunks = split_text(text, max_chars=60)
    assert len(chunks) > 1
    assert "".join(chunks) == text  # nothing lost, nothing duplicated
    assert all(chunk.endswith("\n") for chunk in chunks)  # no line cut in half


def test_split_keeps_one_oversized_line_whole():
    long_line = "x" * 500
    assert split_text(long_line, max_chars=100) == [long_line]