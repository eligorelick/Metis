from metis_lite.text import html_to_text, normalize, numbers_in, parse_number, passage_found

SOURCE = (
    "Our revenue grew 10% in fiscal 2025, driven by subscription demand.\n"
    "Total revenue | $ 23,769 | $ 21,505\n"
    "The company’s board approved a new $5 billion repurchase program—its largest.\n"
)


def test_exact_passage_found() -> None:
    assert passage_found("Our revenue grew 10% in fiscal 2025", SOURCE)


def test_quotes_dashes_case_and_spacing_are_normalised() -> None:
    assert passage_found("the company's board approved a new $5 billion repurchase program-its largest", SOURCE)
    assert passage_found("Total revenue $23,769 $21,505", SOURCE)


def test_changed_word_fails() -> None:
    assert not passage_found("Our revenue grew 12% in fiscal 2025", SOURCE)


def test_ellipsis_and_short_passages_fail() -> None:
    assert not passage_found("Our revenue grew ... subscription demand", SOURCE)
    assert not passage_found("10%", SOURCE)


def test_short_filed_cells_keep_the_same_word_and_number_boundaries() -> None:
    assert passage_found("Revenue | 20", "Revenue | 20", figure=True)
    assert not passage_found("Revenue | 20", "Revenue | 20")
    assert not passage_found("Revenue | 20", "Revenue | 200", figure=True)
    assert not passage_found("", "Revenue | 20", figure=True)


def test_passage_cut_from_inside_a_number_fails() -> None:
    source = "Net sales were $1.5 million in fiscal 2025, and operating income was $2,115 million. Growth—15% of sales."
    for cut in ("5 million in fiscal 2025", "115 million.", "Net sales were $1", "income was $2,1"):
        assert not passage_found(cut, source), cut
    whole = ("$1.5 million in fiscal 2025", "operating income was $2,115 million.", "in fiscal 2025, and operating")
    for passage in (*whole, "15% of sales."):
        assert passage_found(passage, source), passage
    for amount in ("1.5", "1,500"):
        full = f"Expenses fell {amount} million dollars."
        assert not passage_found(full[: len("Expenses fell 1.")], full)
        assert not passage_found(full[len("Expenses fell 1") :], full)
        assert passage_found(full, full)
    assert passage_found("Expenses fell 1.", "Expenses fell 1. Demand improved.")


def test_passage_across_line_break() -> None:
    assert passage_found("driven by subscription demand. Total revenue", SOURCE)


def test_normalize_is_stable() -> None:
    assert normalize("  A “B”\n–C ") == 'a "b" -c'


def test_html_tables_become_rows() -> None:
    html = (
        "<html><head><style>x{}</style></head><body><p>Intro <b>text</b></p>"
        "<table><tr><td>Revenue</td><td>$</td><td>1,234</td><td>(56</td><td>)</td></tr></table>"
        "<div style='display:none'>hidden</div><ix:header>tags</ix:header><p>End&amp;done</p></body></html>"
    )
    text = html_to_text(html)
    assert "Intro text" in text
    assert "Revenue | $ 1,234 | (56)" in text
    assert "hidden" not in text and "tags" not in text
    assert "End&done" in text


def test_br_inside_cell_does_not_split_row() -> None:
    text = html_to_text("<table><tr><td>Total<br>assets</td><td>9</td></tr></table>")
    assert "Total assets | 9" in text


def test_parse_number() -> None:
    assert parse_number("1,234.5") == 1234.5
    assert parse_number("(12)") == -12
    assert parse_number("$3.10") == 3.10
    assert parse_number("n/a") is None


def test_numbers_in() -> None:
    assert numbers_in("Revenue rose 10.50% to $23,769 million in 2025.") >= {"10.50", "10.5", "23769", "2025"}


def test_passage_must_match_whole_words() -> None:
    from metis_lite.text import passage_found

    src = "The segment reported unprofitable operations in 2025, and profitable operations in 2024."
    assert passage_found("profitable operations in 2024", src)
    assert not passage_found("profitable operations in 2025", src)  # only "unprofitable" precedes 2025


def test_research_text_preserves_captions_open_cells_and_row_fragments() -> None:
    assert html_to_text("<tr><td>Assets</td><td>$</td><td>500</td></tr>") == "Assets | $ 500\n"
    assert html_to_text("<table><caption>2025</caption><tr><td>A<td>B</tr></table>") == "2025\nA | B\n"
