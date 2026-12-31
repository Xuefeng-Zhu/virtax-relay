from server import brief_choice as ch

def test_eq_same_subject_different_values():
    assert ch._conflict('x == 10', 'x == 20') is True


def test_eq_different_subjects_fall_through():
    a, b = 'x == 10', 'y == 20'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)


def test_eq_same_value_no_literal_conflict():
    a, b = 'x == 10', 'x == 10.0'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)


def test_must_show_same_subject():
    assert ch._conflict('Items must show 12', 'Items must show 20') is True


def test_must_show_different_subject_skipped():
    a, b = 'Items must show 12', 'Users must show 20'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)


def test_display_items_same_clause():
    assert ch._conflict('Display 20 items after choosing X',
                        'Display 30 items after choosing X') is True


def test_display_items_different_clause_skipped():
    a, b = 'Display 20 items after choosing X', 'Display 30 items after choosing Y'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)


def test_cross_frame_not_matched():
    a, b = 'x == 10', 'Items must show 20'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)


def test_range_wording_skipped():
    a, b = 'x between 10 and 20', 'x between 10 and 30'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)


def test_quantity_input_skipped():
    a, b = 'Set quantity to 20', 'Set quantity to 30'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)


def test_multiple_numbers_skipped():
    a, b = 'Display 20 items in 2 pages', 'Display 30 items in 2 pages'
    assert ch._conflict(a, b) == ch._predicate_conflict(a, b)
