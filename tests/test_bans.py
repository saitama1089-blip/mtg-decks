from datetime import date
from unittest.mock import Mock

import pytest

from dc_importer.bans import COLUMNS, check_bans, load_bans, read_bans

HEADER = ",".join(COLUMNS)
GOOD = [
    "Tasigur,banned_as_commander,2024-01-01,2025-03-31,https://a,https://b,banned before 2024",
    "Necrotic Ooze,banned,2024-01-01,,https://a,,banned before 2024",
    "Breya,banned_as_commander,2024-01-01,2025-01-27,https://a,https://c,",
    "Breya,banned_as_commander,2026-01-01,,https://d,,banned again",
    "Breya,banned,2025-06-01,2026-01-01,https://e,https://d,moved back",
]


def write(tmp_path, *lines, header=HEADER):
    path = tmp_path / "bans.csv"
    path.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")
    return path


def test_reads_periods_and_empty_cells_become_null(tmp_path):
    rows = read_bans(write(tmp_path, *GOOD))
    assert len(rows) == 5
    assert rows[1]["unbanned_on"] is None and rows[1]["unban_source_url"] is None
    assert rows[0] == {
        "card_name": "Tasigur",
        "ban_type": "banned_as_commander",
        "banned_on": "2024-01-01",
        "unbanned_on": "2025-03-31",
        "source_url": "https://a",
        "unban_source_url": "https://b",
        "notes": "banned before 2024",
    }


@pytest.mark.parametrize(
    "line,message",
    [
        ("Fire // Ice,banned,2024-01-01,,,,", "front-face"),
        ("Fire,restricted,2024-01-01,,,,", "ban_type"),
        ("Fire,banned,01/02/2024,,,,", "YYYY-MM-DD"),
        ("Fire,banned,2024-05-01,2024-05-01,,,", "after banned_on"),
    ],
)
def test_bad_rows_are_rejected_before_sending(tmp_path, line, message):
    with pytest.raises(ValueError, match=message):
        read_bans(write(tmp_path, line))


def test_overlapping_periods_are_rejected(tmp_path):
    lines = ["Fire,banned,2024-01-01,,,,", "Fire,banned,2025-01-01,,,,"]
    with pytest.raises(ValueError, match="overlapping banned"):
        read_bans(write(tmp_path, *lines))
    # Back-to-back periods are fine: the unban date is the next ban's start.
    assert len(read_bans(write(tmp_path, "Fire,banned,2024-01-01,2025-01-01,,,", lines[1])))


def test_wrong_columns_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="columns"):
        read_bans(write(tmp_path, header="card,type,from,to"))


def test_load_sends_every_period_and_reports_rejections(tmp_path):
    client = Mock()
    client.rpc.return_value = {
        "inserted": 4,
        "updated": 0,
        "unchanged": 0,
        "failed": 1,
        "bans": [{"action": "inserted"}] * 4
        + [{"action": "error", "card_name": "Breya", "error": "Overlaps"}],
    }
    result = load_bans(client, write(tmp_path, *GOOD))
    function, arguments = client.rpc.call_args.args
    assert function == "upsert_bans" and len(arguments["p_bans"]) == 5
    assert result["inserted"] == 4 and result["failed"] == 1
    assert result["errors"][0]["card_name"] == "Breya"


def test_check_compares_todays_bans_with_scryfall():
    client = Mock()
    client.rpc.return_value = [
        {"card_name": "Necrotic Ooze", "ban_type": "banned"},
        {"card_name": "Fire", "ban_type": "banned"},
        {"card_name": "Tasigur", "ban_type": "banned_as_commander"},
    ]
    http = Mock()
    http.search.return_value = [{"name": "Fire // Ice"}, {"name": "Black Lotus"}]
    result = check_bans(http, client, date(2026, 11, 20))
    client.rpc.assert_called_once_with("bans_on", {"p_date": "2026-11-20"})
    http.search.assert_called_once_with("banned:duel")
    assert result["only_on_scryfall"] == ["Black Lotus"]
    assert result["only_here"] == ["Necrotic Ooze"]
    assert not result["matches"]
    http.search.return_value = [{"name": "Fire // Ice"}, {"name": "Necrotic Ooze"}]
    assert check_bans(http, client, date(2026, 11, 20))["matches"]
