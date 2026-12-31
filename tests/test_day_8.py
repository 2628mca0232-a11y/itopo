import sys
sys.path.insert(0, '.')

from solutions.day_8 import Solution

def test_rotation():
    sol = Solution()
    
    # Test case 1
    n = 4
    expected = [2, 1, 4, 3]
    result = sol.rotation(n)
    assert result == expected, f"Test case 1 failed: expected {expected}, got {result}"
    
    # Test case 2
    n = 3
    expected = [3, 1, 2]
    result = sol.rotation(n)
    assert result == expected, f"Test case 2 failed: expected {expected}, got {result}"
    
    # Edge case 3
    n = 1
    expected = [1]
    result = sol.rotation(n)
    assert result == expected, f"Edge case 3 failed: expected {expected}, got {result}"
    
    print("ALL_TESTS_PASSED")

if __name__ == "__main__":
    test_rotation()
