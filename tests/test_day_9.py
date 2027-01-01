import sys
sys.path.insert(0, '.')
from solutions.day_9 import Solution

def test_minDecreasingSub():
    solution = Solution()
    
    # Test case 1
    arr1 = [3, 5, 1, 2]
    expected1 = 2
    result1 = solution.minDecreasingSub(arr1)
    assert result1 == expected1, f"Test case 1 failed: expected {expected1}, got {result1}"
    
    # Test case 2
    arr2 = [3, 3, 3]
    expected2 = 3
    result2 = solution.minDecreasingSub(arr2)
    assert result2 == expected2, f"Test case 2 failed: expected {expected2}, got {result2}"
    
    # Test case 3
    arr3 = [10, 9, 8, 7, 6, 5, 4, 3, 2, 1]
    expected3 = 1
    result3 = solution.minDecreasingSub(arr3)
    assert result3 == expected3, f"Test case 3 failed: expected {expected3}, got {result3}"
    
    # Test case 4
    arr4 = [1]
    expected4 = 1
    result4 = solution.minDecreasingSub(arr4)
    assert result4 == expected4, f"Test case 4 failed: expected {expected4}, got {result4}"
    
    # Test case 5
    arr5 = [1, 2, 3, 4, 5]
    expected5 = 5
    result5 = solution.minDecreasingSub(arr5)
    assert result5 == expected5, f"Test case 5 failed: expected {expected5}, got {result5}"
    
    print("ALL_TESTS_PASSED")

if __name__ == "__main__":
    test_minDecreasingSub()
