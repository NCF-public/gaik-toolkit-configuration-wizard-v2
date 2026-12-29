"""How many of the AI's fields a reviewer changed (case_service.field_changes)."""

from wizard_api.services.case_service import approval_changes, field_changes


def test_a_record_approved_as_it_was_has_no_changes():
    record = {"site": "A15", "lines": [{"sku": "B-1", "qty": 2}]}
    assert field_changes(record, record) == (3, [])


def test_a_changed_value_is_named_by_its_path():
    before = {"records": [{"task_type": "", "quantity": None}, {"task_type": "vie"}]}
    after = {"records": [{"task_type": "kerää", "quantity": None}, {"task_type": "vie"}]}
    assert field_changes(before, after) == (3, ["records[0].task_type"])


def test_a_row_the_reviewer_added_or_took_out_counts_as_changed():
    before = {"rows": [{"a": 1}, {"a": 2}]}
    after = {"rows": [{"a": 1}]}
    assert field_changes(before, after) == (2, ["rows[1].a (removed)"])
    assert field_changes(after, before) == (2, ["rows[1].a"])


def test_a_list_of_records_is_read_item_by_item():
    assert field_changes([{"x": 1}, {"x": 2}], [{"x": 1}, {"x": 3}]) == (2, ["[1].x"])


def test_a_missing_ai_record_counts_every_approved_field_as_changed():
    assert field_changes(None, {"x": 1, "y": 2}) == (2, ["x", "y"])


def test_an_approval_leaves_out_the_review_status_it_sets_itself():
    before = {"topic": "budget", "review_status": "pending"}
    assert approval_changes(before, {**before, "review_status": "approved"}) == (2, [])
    changed = {"topic": "costs", "review_status": "approved"}
    assert approval_changes(before, changed) == (2, ["topic"])


def test_a_record_with_no_review_status_is_compared_as_it_is():
    assert approval_changes({"x": 1}, {"x": 1, "review_status": "approved"}) == (
        2,
        ["review_status"],
    )


def test_a_whole_number_the_browser_sent_back_without_its_decimal_is_the_same():
    before = {"quantity": 5.0, "rows": [{"kg": 2.0}, {"kg": 2.5}]}
    after = {"quantity": 5, "rows": [{"kg": 2}, {"kg": 2.5}]}
    assert field_changes(before, after) == (3, [])
    assert field_changes({"ok": True}, {"ok": 1}) == (1, ["ok"])


def test_taking_out_the_first_row_leaves_the_others_unchanged():
    before = {"rows": [{"a": 1}, {"a": 2}, {"a": 3}]}
    assert field_changes(before, {"rows": [{"a": 2}, {"a": 3}]}) == (3, ["rows[0].a (removed)"])


def test_a_row_taken_out_and_the_next_one_edited():
    before = {"rows": [{"a": 1, "b": 1}, {"a": 2, "b": 2}, {"a": 3, "b": 3}]}
    after = {"rows": [{"a": 2, "b": 9}, {"a": 3, "b": 3}]}
    changed = ["rows[0].a (removed)", "rows[0].b (removed)", "rows[0].b"]
    assert field_changes(before, after) == (6, changed)


def test_filling_some_of_several_empty_rows_changes_only_those_fields():
    before = {"rows": [{"a": "", "b": None}] * 3}
    after = {"rows": [{"a": "x", "b": None}, {"a": "", "b": None}, {"a": "y", "b": None}]}
    assert field_changes(before, after) == (6, ["rows[0].a", "rows[2].a"])


def test_a_row_of_empty_values_taken_out_counts_as_changed():
    before = {"rows": [{"a": 1}, {"a": None}]}
    assert field_changes(before, {"rows": [{"a": 1}]}) == (2, ["rows[1].a (removed)"])


def test_an_empty_record_has_no_fields():
    for empty in ({}, [], None):
        assert field_changes(empty, empty) == (0, [])
    assert field_changes({"rows": []}, {"rows": []}) == (1, [])
    assert field_changes({"rows": None}, {"rows": [{"a": 1}]}) == (1, ["rows[0].a"])


def test_a_single_value_replaced_by_a_group_counts_as_changed():
    assert field_changes({"x": "a"}, {"x": {"y": 1}}) == (2, ["x", "x.y"])


def test_tables_too_large_to_match_are_compared_by_position():
    before = {"rows": [{"a": i} for i in range(200)]}
    after = {"rows": [{"a": -i - 1} for i in range(200)]}
    total, changed = field_changes(before, after)
    assert (total, len(changed)) == (200, 200)
