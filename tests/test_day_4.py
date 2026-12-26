import sys

sys.path.insert(0, ".")
from solutions.day_4 import Solution


def test_bitonic_array():
    solution = Solution()

    cases = (
        (5, 3, 10, [9, 10, 9, 8, 7]),
        (7, 2, 5, [2, 3, 4, 5, 4, 3, 2]),
        (6, 1, 3, [-1]),
        (3, 1, 3, [2, 3, 2]),
        (1, 1, 1, [-1]),
        (3, 1, 2, [1, 2, 1]),
        (5, 1, 3, [1, 2, 3, 2, 1]),
    )
    for n, lower, upper, expected in cases:
        actual = solution.bitonicArray(n, lower, upper)
        assert actual == expected, (
            f"bitonicArray({n}, {lower}, {upper}) expected {expected}, got {actual}"
        )

    print("ALL_TESTS_PASSED")


if __name__ == "__main__":
    test_bitonic_array()
