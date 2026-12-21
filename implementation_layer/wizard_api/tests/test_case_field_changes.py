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
    assert field_changes(before, after) == (2, ["rows[1].a"])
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
