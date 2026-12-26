import sys
sys.path.insert(0, '.')
from solutions.day_3 import Solution

def test_minDeques():
    solution = Solution()
    
    # Test case 1
    arr1 = [3, 6, 0, 9, 5, 4]
    expected1 = 2
    result1 = solution.minDeques(arr1)
    assert result1 == expected1, f"Test case 1 failed: expected {expected1}, got {result1}"
    
    # Test case 2
    arr2 = [50, 45, 55, 60, 65, 40, 70, 35, 30, 75]
    expected2 = 1
    result2 = solution.minDeques(arr2)
    assert result2 == expected2, f"Test case 2 failed: expected {expected2}, got {result2}"
    
    # Test case 3 (edge case: single element)
    arr3 = [1]
    expected3 = 1
    result3 = solution.minDeques(arr3)
    assert result3 == expected3, f"Test case 3 failed: expected {expected3}, got {result3}"
    
    print("ALL_TESTS_PASSED")

if __name__ == "__main__":
    test_minDeques()
