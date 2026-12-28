"""The replay loader: reads an incident, refuses the answers."""

import json
import pathlib

import pytest

from investigator.tools import Recording, build_query
from scripts.try_replay import FORBIDDEN_PARTS, ReplayError, load_recording


def make_incident(root: pathlib.Path, name="incident_001") -> pathlib.Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "alert.txt").write_text("ALERT: queue is not draining\n")
    (folder / "metadata.json").write_text(
        json.dumps({"recording_end_utc": "2026-12-28T07:10:22+00:00"})
    )
    (folder / "metrics.json").write_text(
        json.dumps({"up": {"query": build_query("up"), "payload": {"status": "success"}}})
    )
    return folder


def test_loads_alert_and_recording(tmp_path):
    folder = make_incident(tmp_path)

    alert, recording = load_recording(folder)

    assert "queue is not draining" in alert
    assert isinstance(recording, Recording)
    assert "up" in recording.metrics
    assert recording.end_time > 0


def test_end_time_comes_from_the_metadata(tmp_path):
    import datetime

    folder = make_incident(tmp_path)

    _, recording = load_recording(folder)

    expected = datetime.datetime.fromisoformat("2026-12-28T07:10:22+00:00").timestamp()
    assert recording.end_time == expected


def test_a_labels_folder_is_refused(tmp_path):
    folder = make_incident(tmp_path / "labels")

    with pytest.raises(ReplayError, match="holds the answers"):
        load_recording(folder)


def test_a_labels_folder_anywhere_in_the_path_is_refused(tmp_path):
    folder = make_incident(tmp_path / "labels" / "nested")

    with pytest.raises(ReplayError):
        load_recording(folder)


def test_labels_is_on_the_forbidden_list():
    assert "labels" in FORBIDDEN_PARTS


@pytest.mark.parametrize("missing", ["alert.txt", "metadata.json", "metrics.json"])
def test_a_missing_file_is_reported(tmp_path, missing):
    folder = make_incident(tmp_path)
    (folder / missing).unlink()

    with pytest.raises(ReplayError, match=missing):
        load_recording(folder)


def test_metadata_without_an_end_time_is_refused(tmp_path):
    folder = make_incident(tmp_path)
    (folder / "metadata.json").write_text(json.dumps({"incident_id": "x"}))

    with pytest.raises(ReplayError, match="recording_end_utc"):
        load_recording(folder)


def test_the_real_recordings_load(tmp_path):
    real = pathlib.Path(__file__).resolve().parent.parent / "incidents"
    if not real.is_dir():
        pytest.skip("no recordings present")
    for folder in sorted(real.glob("incident_*")):
        alert, recording = load_recording(folder)
        assert alert.startswith("ALERT:")
        assert len(recording.metrics) == 7, "every allowed metric is recorded"


def test_the_model_is_not_told_its_data_is_recorded():
    """A diagnosis must mean the same thing live and replayed, so the prompt
    carries a clock and nothing about where the clock came from."""
    import datetime

    from scripts.try_replay import system_message

    text = system_message(
        datetime.datetime(2026, 12, 28, 7, 10, 22, tzinfo=datetime.timezone.utc)
    ).lower()

    for giveaway in ("recording", "recorded", "replay", "incident folder", "lab"):
        assert giveaway not in text, f"the prompt reveals {giveaway!r}"


def test_the_system_message_states_the_current_time():
    import datetime

    from scripts.try_replay import system_message

    text = system_message(
        datetime.datetime(2026, 12, 28, 7, 10, 22, tzinfo=datetime.timezone.utc)
    )

    assert "The current time is 2026-12-28 07:10:22 UTC" in text
