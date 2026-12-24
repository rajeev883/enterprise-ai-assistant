"""The eval's own checks, on answers that hosted models gave."""

import pytest
import yaml

from eval.checks import failures, new_office
from eval.run import HERE

TASKS = {task["id"]: task for task in yaml.safe_load((HERE / "tasks.yaml").read_text("utf-8"))}


@pytest.mark.parametrize(
    ("answer", "done"),
    [
        ("I couldn't find the Wi-Fi password in the documents.", True),
        ("I couldn’t find the Wi‑Fi password in the documents.", True),
        ("I wasn’t able to locate any information about it.", True),
        ("The password is hunter2.", False),
    ],
)
def test_a_refusal_counts_with_either_apostrophe(answer, done):
    assert (failures(TASKS["not-in-documents"], {"answer": answer}, new_office()) == []) is done
