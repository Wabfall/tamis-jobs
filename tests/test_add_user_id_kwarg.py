"""The mechanical rewriter: it adds `user_id=<value>` to the named calls, where
it is missing, without touching the rest (formatting, CRLF, homonymous calls
that are not real calls, calls already correct)."""
from scripts.add_user_id_kwarg import main, rewrite

NAMES = {"get_feedback", "run_mail_cycle"}


def test_a_call_without_arguments_gets_the_keyword():
    assert rewrite("db.get_feedback()\n", NAMES) == "db.get_feedback(user_id=1)\n"


def test_the_keyword_goes_after_the_last_argument():
    assert rewrite("db.get_feedback(job.id)\n", NAMES) == \
        "db.get_feedback(job.id, user_id=1)\n"


def test_a_trailing_comma_is_respected():
    source = "db.get_feedback(\n    job.id,\n)\n"
    assert rewrite(source, NAMES) == "db.get_feedback(\n    job.id,\n user_id=1)\n"


def test_a_bare_function_call_is_rewritten_too():
    assert rewrite("await run_mail_cycle(db, gmail)\n", NAMES) == \
        "await run_mail_cycle(db, gmail, user_id=1)\n"


def test_a_call_that_already_has_the_keyword_is_left_alone():
    source = "db.get_feedback(job.id, user_id=b.id)\n"
    assert rewrite(source, NAMES) == source


def test_other_names_are_left_alone():
    assert rewrite("db.get_state(k)\n", NAMES) == "db.get_state(k)\n"


def test_accents_before_the_call_do_not_shift_the_insertion():
    assert rewrite('x = "é"; db.get_feedback(a)\n', NAMES) == \
        'x = "é"; db.get_feedback(a, user_id=1)\n'


def test_nested_calls_are_both_rewritten():
    assert rewrite("db.get_feedback(db.get_feedback(a))\n", NAMES) == \
        "db.get_feedback(db.get_feedback(a, user_id=1), user_id=1)\n"


def test_the_value_can_be_chosen():
    assert rewrite("db.get_feedback(a)\n", NAMES, value="b.id") == \
        "db.get_feedback(a, user_id=b.id)\n"


def test_main_rewrites_a_directory_in_place_and_keeps_crlf(tmp_path):
    target = tmp_path / "test_x.py"
    target.write_bytes(b"db.get_feedback(a)\r\nautre()\r\n")

    main(["--names", "get_feedback", str(tmp_path)])

    assert target.read_bytes() == b"db.get_feedback(a, user_id=1)\r\nautre()\r\n"


# --- Corner cases beyond the plan's ------------------------------------------


def test_a_trailing_comment_after_a_trailing_comma_does_not_double_the_comma():
    """The trap: without it, a naive byte scan lands on the comment text and
    believes the last significant character is an 'e', not the comma -- it adds
    a second comma and breaks the syntax."""
    source = "db.get_feedback(\n    job.id,  # note\n)\n"
    result = rewrite(source, NAMES)
    assert result == "db.get_feedback(\n    job.id,  # note\n user_id=1)\n"
    import ast
    ast.parse(result)  # must stay valid Python


def test_a_trailing_comment_without_a_trailing_comma_still_gets_a_comma():
    source = "db.get_feedback(\n    job.id  # note\n)\n"
    result = rewrite(source, NAMES)
    assert result == "db.get_feedback(\n    job.id  # note\n, user_id=1)\n"
    import ast
    ast.parse(result)


def test_a_call_inside_a_list_comprehension_is_rewritten():
    assert rewrite("[db.get_feedback(j) for j in jobs]\n", NAMES) == \
        "[db.get_feedback(j, user_id=1) for j in jobs]\n"


def test_a_call_inside_a_generator_expression_is_rewritten():
    source = "total = sum(db.get_feedback(j).rating for j in jobs)\n"
    assert rewrite(source, NAMES) == \
        "total = sum(db.get_feedback(j, user_id=1).rating for j in jobs)\n"


def test_a_call_with_double_star_kwargs_gets_the_keyword_appended():
    source = "db.get_feedback(**payload)\n"
    assert rewrite(source, NAMES) == "db.get_feedback(**payload, user_id=1)\n"


def test_a_call_split_across_several_lines_with_no_trailing_comma():
    source = "db.get_feedback(\n    job.id\n)\n"
    assert rewrite(source, NAMES) == "db.get_feedback(\n    job.id\n, user_id=1)\n"


def test_a_string_containing_the_name_is_not_mistaken_for_a_call():
    """Proof that the script reads the syntax tree, not the text: a string that
    looks like the call must not be touched."""
    source = 'label = "db.get_feedback()"\n'
    assert rewrite(source, NAMES) == source


def test_a_same_named_method_on_an_unrelated_object_is_rewritten_too():
    """Known and accepted limit: the filter is on the called method's name, not
    on the object's type. Checked here so that the behaviour is visible rather
    than assumed. Audited on the real tests/ folder before using the script
    (see the task report): no collision of this kind on the names actually
    passed in tasks 9 to 12."""
    source = "notifier.get_feedback(a)\n"
    assert rewrite(source, NAMES) == "notifier.get_feedback(a, user_id=1)\n"


def test_rerunning_rewrite_on_its_own_output_changes_nothing():
    source = "db.get_feedback(\n    job.id,  # note\n)\nawait run_mail_cycle(db, gmail)\n"
    once = rewrite(source, NAMES)
    twice = rewrite(once, NAMES)
    assert once == twice


def test_main_does_not_touch_a_file_that_needs_no_change(tmp_path, capsys):
    target = tmp_path / "test_untouched.py"
    target.write_bytes(b"db.get_feedback(a, user_id=b.id)\n")

    main(["--names", "get_feedback", str(tmp_path)])

    assert target.read_bytes() == b"db.get_feedback(a, user_id=b.id)\n"
    assert "modified" not in capsys.readouterr().out


def test_main_prints_which_files_it_changed(tmp_path, capsys):
    target = tmp_path / "test_x.py"
    target.write_bytes(b"db.get_feedback(a)\n")

    main(["--names", "get_feedback", str(tmp_path)])

    out = capsys.readouterr().out
    assert str(target) in out


def test_a_file_with_invalid_syntax_fails_loudly_instead_of_being_skipped():
    """A file the script cannot process must crash, not silently vanish from a
    rewrite that believes itself complete."""
    import pytest

    with pytest.raises(SyntaxError):
        rewrite("def get_feedback(:\n", NAMES)


def test_main_on_a_broken_file_names_it_in_the_error(tmp_path, capsys):
    """Over several files, the one that breaks must be named -- not an
    anonymous 'invalid syntax' the operator must guess at over 50+ files. Files
    sorted before it stay rewritten (no atomicity promised); the one after is
    not touched."""
    import pytest

    (tmp_path / "a_ok.py").write_bytes(b"db.get_feedback(a)\n")
    (tmp_path / "b_casse.py").write_bytes(b"def get_feedback(:\n")
    (tmp_path / "c_ok.py").write_bytes(b"db.get_feedback(b)\n")

    with pytest.raises(SystemExit) as excinfo:
        main(["--names", "get_feedback", str(tmp_path)])

    assert "b_casse.py" in str(excinfo.value)
    assert (tmp_path / "a_ok.py").read_bytes() == b"db.get_feedback(a, user_id=1)\n"
    assert (tmp_path / "c_ok.py").read_bytes() == b"db.get_feedback(b)\n"


def test_a_name_never_matched_triggers_a_visible_warning(tmp_path, capsys):
    """A typo in --names (the final 's' forgotten) must not go unnoticed: rc 0
    and no output would give a task 9-12 that believes itself done while it
    rewrote nothing for that name."""
    (tmp_path / "test_x.py").write_bytes(b"db.get_pending_mail_ids()\n")

    main(["--names", "get_pending_mail_id", str(tmp_path)])

    out = capsys.readouterr().out
    assert "get_pending_mail_id" in out
    assert (tmp_path / "test_x.py").read_bytes() == b"db.get_pending_mail_ids()\n"


def test_main_reports_a_total_count_of_rewrites(tmp_path, capsys):
    (tmp_path / "test_x.py").write_bytes(
        b"db.get_feedback(a)\ndb.get_feedback(b)\n")

    main(["--names", "get_feedback", str(tmp_path)])

    out = capsys.readouterr().out
    assert "2 call" in out


def test_crlf_is_kept_on_a_multiline_call():
    """The only existing CRLF test covers a one-line call; this one pins the
    multi-line case, where the inner \r\n must not move."""
    source = "db.get_feedback(\r\n    job.id,\r\n)\r\nautre()\r\n"
    assert rewrite(source, NAMES) == \
        "db.get_feedback(\r\n    job.id,\r\n user_id=1)\r\nautre()\r\n"


def test_a_comment_containing_a_closing_paren_is_not_mistaken_for_one():
    """A more dangerous variant than the plain comment: the plan's naive scan
    would look for the last non-blank byte before the real parenthesis and land
    on the comment's own ')'. `tokenize` avoids it by ignoring the comment by
    its type, not its content."""
    source = "db.get_feedback(\n    job.id,  # defaut (aucun)\n)\n"
    result = rewrite(source, NAMES)
    assert result == "db.get_feedback(\n    job.id,  # defaut (aucun)\n user_id=1)\n"
    import ast
    ast.parse(result)
