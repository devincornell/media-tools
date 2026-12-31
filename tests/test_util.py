import pytest

from mediatools.util import format_memory


@pytest.mark.parametrize(("size", "text"), [
    (999, "999.00 Bytes"), (1_000, "1.00 kB"), (66_866, "66.87 kB"), (2_500_000, "2.50 MB"), (3_000_000_000, "3.00 GB"),
])
def test_format_memory_units(size: int, text: str):
    assert format_memory(size) == text
