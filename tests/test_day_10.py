import sys
sys.path.insert(0, '.')

from solutions.day_10 import Solution

def test_solution():
    sol = Solution()
    
    # Test case 1
    arr1 = [1, 2, 3, 4, 5]
    l1, r1 = 2, 5
    expected1 = 14
    result1 = sol.countSubarrays(arr1, l1, r1)
    assert result1 == expected1, f"Test case 1 failed: expected {expected1}, got {result1}"
    
    # Test case 2
    arr2 = [3, 1, 6, 4]
    l2, r2 = 3, 6
    expected2 = 9
    result2 = sol.countSubarrays(arr2, l2, r2)
    assert result2 == expected2, f"Test case 2 failed: expected {expected2}, got {result2}"
    
    # Test case 3
    arr3 = [1, 2, 3, 4]
    l3, r3 = 5, 7
    expected3 = 0
    result3 = sol.countSubarrays(arr3, l3, r3)
    assert result3 == expected3, f"Test case 3 failed: expected {expected3}, got {result3}"
    
    # Edge case 1: single element
    arr4 = [1]
    l4, r4 = 1, 1
    expected4 = 1
    result4 = sol.countSubarrays(arr4, l4, r4)
    assert result4 == expected4, f"Edge case 1 failed: expected {expected4}, got {result4}"
    
    print("ALL_TESTS_PASSED")

if __name__ == "__main__":
    test_solution()
