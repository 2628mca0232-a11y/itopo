import sys
sys.path.insert(0, '.')
from solutions.day_4 import Solution

def test_bitonicArray():
    sol = Solution()
    
    # Test case 1
    n = 5
    l = 3
    r = 10
    expected = [9, 10, 9, 8, 7]
    result = sol.bitonicArray(n, l, r)
    assert result == expected, f"Test case 1 failed: expected {expected}, got {result}"
    
    # Test case 2
    n = 7
    l = 2
    r = 5
    expected = [2, 3, 4, 5, 4, 3, 2]
    result = sol.bitonicArray(n, l, r)
    assert result == expected, f"Test case 2 failed: expected {expected}, got {result}"
    
    # Test case 3
    n = 6
    l = 1
    r = 3
    expected = [-1]
    result = sol.bitonicArray(n, l, r)
    assert result == expected, f"Test case 3 failed: expected {expected}, got {result}"
    
    # Test case 4
    n = 3
    l = 1
    r = 3
    expected = [2, 3, 2]
    result = sol.bitonicArray(n, l, r)
    assert result == expected, f"Test case 4 failed: expected {expected}, got {result}"
    
    # Test case 5
    n = 1
    l = 1
    r = 1
    expected = [-1]
    result = sol.bitonicArray(n, l, r)
    assert result == expected, f"Test case 5 failed: expected {expected}, got {result}"
    
    assert sol.bitonicArray(3, 1, 2) == [1, 2, 1]
    assert sol.bitonicArray(5, 1, 3) == [1, 2, 3, 2, 1]

    print("ALL_TESTS_PASSED")

test_bitonicArray()
