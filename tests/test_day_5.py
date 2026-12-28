import sys
sys.path.insert(0, '.')
from solutions.day_5 import Solution

def test_subarrayRanges():
    solution = Solution()
    
    # Test case 1
    arr1 = [1, 2, 3]
    expected_output1 = 4
    actual_output1 = solution.subarrayRanges(arr1)
    assert actual_output1 == expected_output1, f"Test case 1 failed: expected {expected_output1}, got {actual_output1}"
    
    # Test case 2
    arr2 = [-32, 0, -2, 72]
    expected_output2 = 318
    actual_output2 = solution.subarrayRanges(arr2)
    assert actual_output2 == expected_output2, f"Test case 2 failed: expected {expected_output2}, got {actual_output2}"
    
    # Edge case 3
    arr3 = [1]
    expected_output3 = 0
    actual_output3 = solution.subarrayRanges(arr3)
    assert actual_output3 == expected_output3, f"Edge case 3 failed: expected {expected_output3}, got {actual_output3}"
    
    print("ALL_TESTS_PASSED")

if __name__ == "__main__":
    test_subarrayRanges()
