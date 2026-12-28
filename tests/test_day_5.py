import random
import sys

sys.path.insert(0, ".")
from solutions.day_5 import Solution


def brute_force(arr: list[int]) -> int:
    total = 0
    for start in range(len(arr)):
        low = high = arr[start]
        for end in range(start, len(arr)):
            low = min(low, arr[end])
            high = max(high, arr[end])
            total += high - low
    return total


def test_subarray_ranges():
    solution = Solution()
    cases = (
        ([1, 2, 3], 4),
        ([-32, 0, -2, 72], 318),
        ([1], 0),
        ([2, 2, 2], 0),
        ([3, 1, 2], 5),
    )
    for arr, expected in cases:
        actual = solution.subarrayRanges(arr)
        assert actual == expected, f"arr={arr}: expected {expected}, got {actual}"

    rng = random.Random(2026)
    for _ in range(100):
        arr = [rng.randint(-10, 10) for _ in range(rng.randint(1, 8))]
        expected = brute_force(arr)
        actual = solution.subarrayRanges(arr)
        assert actual == expected, f"arr={arr}: expected {expected}, got {actual}"

    n = 100_000
    expected = n * (n - 1) * (n + 1) // 6
    actual = solution.subarrayRanges(list(range(n)))
    assert actual == expected, f"large increasing input: expected {expected}, got {actual}"

    print("ALL_TESTS_PASSED")


if __name__ == "__main__":
    test_subarray_ranges()
