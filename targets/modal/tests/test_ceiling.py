"""The ceiling of a session (C53). The expected figures are worked by hand from
the prices in "What it costs" of the milestone 4 breakdown: L4 $0.000206, a CPU
core $0.0000131 and a GiB of memory $0.00000222, each a second."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from slm_ocr_modal.budget import FunctionResources, RefusedError, session_ceiling

# The engine container of C54: an L4, limited to 4 cores and 24 GiB, one at most.
ENGINE = FunctionResources(
    name="serve", gpu="L4", cpu_limit=4, memory_limit_mib=24_576, max_containers=1
)
HOUR = timedelta(hours=1)


def test_an_engine_container_for_an_hour() -> None:
    # 3,600 x (0.000206 + 4 x 0.0000131 + 24 x 0.00000222)
    assert session_ceiling([ENGINE], HOUR) == Decimal("1.122048")


def test_a_function_without_a_gpu() -> None:
    download = FunctionResources(
        name="download", gpu=None, cpu_limit=2, memory_limit_mib=8192, max_containers=1
    )

    # 900 x (2 x 0.0000131 + 8 x 0.00000222)
    assert session_ceiling([download], timedelta(minutes=15)) == Decimal("0.039564")


@pytest.mark.parametrize(
    ("functions", "limit", "expected"),
    [
        # Without the GPU: 3,600 x (4 x 0.0000131 + 24 x 0.00000222)
        ([replace(ENGINE, gpu=None)], HOUR, "0.380448"),
        # 8 cores: 1.122048 + 3,600 x 4 x 0.0000131
        ([replace(ENGINE, cpu_limit=8)], HOUR, "1.310688"),
        # 32 GiB: 1.122048 + 3,600 x 8 x 0.00000222
        ([replace(ENGINE, memory_limit_mib=32_768)], HOUR, "1.185984"),
        # Three containers
        ([replace(ENGINE, max_containers=3)], HOUR, "3.366144"),
        # Half the time
        ([ENGINE], timedelta(minutes=30), "0.561024"),
        # Two functions add up
        ([ENGINE, replace(ENGINE, name="other")], HOUR, "2.244096"),
    ],
    ids=["gpu", "cpu-limit", "memory-limit", "max-containers", "limit", "functions"],
)
def test_each_part_of_the_ceiling_changes_it(
    functions: list[FunctionResources], limit: timedelta, expected: str
) -> None:
    assert session_ceiling(functions, limit) == Decimal(expected)


@pytest.mark.parametrize(
    ("function", "missing"),
    [
        (replace(ENGINE, cpu_limit=None), "CPU limit"),
        (replace(ENGINE, memory_limit_mib=None), "memory limit"),
        (replace(ENGINE, max_containers=None), "max_containers"),
        (replace(ENGINE, cpu_limit=0), "CPU limit"),
        (replace(ENGINE, cpu_limit=float("nan")), "CPU limit"),
        (replace(ENGINE, cpu_limit=float("inf")), "CPU limit"),
        (replace(ENGINE, memory_limit_mib=-1), "memory limit"),
        (replace(ENGINE, max_containers=0), "max_containers"),
        (replace(ENGINE, gpu="A100"), "price"),
        (replace(ENGINE, gpu="L4:2"), "price"),
    ],
)
def test_a_function_that_cannot_be_priced_is_refused(
    function: FunctionResources, missing: str
) -> None:
    with pytest.raises(RefusedError, match=missing) as refused:
        session_ceiling([function], HOUR)

    assert "serve" in str(refused.value)


def test_no_function_at_all_is_refused() -> None:
    with pytest.raises(RefusedError, match="no function"):
        session_ceiling([], HOUR)
