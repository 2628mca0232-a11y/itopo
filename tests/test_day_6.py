import sys
sys.path.insert(0, '.')
from solutions.day_6 import Solution

def test_minSubsets():
    sol = Solution()
    
    # Test case 1
    arr1 = [1, 2, 3, 4]
    expected1 = 1
    result1 = sol.minSubsets(arr1)
    assert result1 == expected1, f"Test case 1 failed: expected {expected1}, got {result1}"
    
    # Test case 2
    arr2 = [1, 2, 3, 3]
    expected2 = 2
    result2 = sol.minSubsets(arr2)
    assert result2 == expected2, f"Test case 2 failed: expected {expected2}, got {result2}"
    
    # Edge case 3: single element
    arr3 = [1]
    expected3 = 1
    result3 = sol.minSubsets(arr3)
    assert result3 == expected3, f"Edge case 3 failed: expected {expected3}, got {result3}"
    
    print("ALL_TESTS_PASSED")

if __name__ == "__main__":
    test_minSubsets()
