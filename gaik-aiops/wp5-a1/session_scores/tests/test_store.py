"""Recovery when MLflow stored a run but the job lost the response."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from session_scores import job


@pytest.fixture
def store():
    store = job.Store.__new__(job.Store)
    store._experiment_id = "1"
    client = store._client = Mock()
    saved = {}

    def search_runs(experiment_ids, filter_string, max_results):
        return saved.get(filter_string, [])

    def create_run(experiment_id, run_name, tags):
        run = SimpleNamespace(
            info=SimpleNamespace(run_id="saved", status="RUNNING"),
            data=SimpleNamespace(tags=tags, params={}),
        )
        for tag, value in tags.items():
            saved[f"tags.`{tag}` = '{value}'"] = [run]
        raise ConnectionError("lost create response")

    client.search_runs.side_effect = search_runs
    client.create_run.side_effect = create_run
    return store


def test_group_recovers_after_lost_create_response(store):
    params = {"environment": "test", "model": "a"}

    def write():
        store.write_group("test|a", "sessions", params, {"sessions": 2}, 1000)

    with pytest.raises(ConnectionError):
        write()
    write()
    client = store._client
    client.create_run.assert_called_once()
    assert client.log_param.call_args_list == [call("saved", k, v) for k, v in params.items()]
    client.set_terminated.assert_called_once_with("saved")
    client.log_metric.assert_called_once_with("saved", "sessions", 2, timestamp=1000, step=1)


def test_version_recovers_after_lost_create_response(store):
    def write():
        store.write_version("s|1", "blueprint", {"model": "a"}, {}, "[]", 1000)

    with pytest.raises(ConnectionError):
        write()
    write()
    client = store._client
    client.create_run.assert_called_once()
    client.set_terminated.assert_called_once_with("saved")
    client.set_tag.assert_called_once_with("saved", "model", "a")
    client.log_text.assert_called_once_with("saved", "[]", job.RATINGS_FILE)


def test_group_only_fills_missing_params_and_preserves_finish_time(store):
    client = store._client
    run = SimpleNamespace(
        info=SimpleNamespace(run_id="saved", status="RUNNING"),
        data=SimpleNamespace(params={"environment": "test"}),
    )
    client.search_runs.side_effect = [[run], [run]]
    params = {"environment": "test", "model": "a"}
    store.write_group("test|a", "sessions", params, {"sessions": 2}, 1000)

    run.info.status = "FINISHED"
    run.data.params.update(params)
    store.write_group("test|a", "sessions", params, {"sessions": 3}, 2000)
    client.create_run.assert_not_called()
    client.log_param.assert_called_once_with("saved", "model", "a")
    client.set_terminated.assert_called_once_with("saved")
    client.log_metric.assert_called_with("saved", "sessions", 3, timestamp=2000, step=2)
