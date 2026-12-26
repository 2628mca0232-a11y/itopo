import sys
sys.path.insert(0, '.')

from solutions.day_3 import Solution

def run_tests():
    sol = Solution()
    
    # Test Case 1: Example from problem description
    arr1 = [3, 6, 0, 9, 5, 4]
    expected1 = 2
    result1 = sol.minDeques(arr1)
    assert result1 == expected1, f"Test 1 Failed: Expected {expected1}, got {result1}"
    
    # Test Case 2: Example from problem description (single deque possible)
    arr2 = [50, 45, 55, 60, 65, 40, 70, 35, 30, 75]
    expected2 = 1
    result2 = sol.minDeques(arr2)
    assert result2 == expected2, f"Test 2 Failed: Expected {expected2}, got {result2}"
    
    # Edge Case: Single element
    arr3 = [42]
    expected3 = 1
    result3 = sol.minDeques(arr3)
    assert result3 == expected3, f"Test 3 Failed: Expected {expected3}, got {result3}"
    
    # Edge Case: Already sorted array
    arr4 = [1, 2, 3, 4, 5]
    expected4 = 1
    result4 = sol.minDeques(arr4)
    assert result4 == expected4, f"Test 4 Failed: Expected {expected4}, got {result4}"
    
    # Edge Case: Reverse sorted array
    arr5 = [5, 4, 3, 2, 1]
    expected5 = 5
    result5 = sol.minDeques(arr5)
    assert result5 == expected5, f"Test 5 Failed: Expected {expected5}, got {result5}"
    
    # Edge Case: Array with zeros
    arr6 = [0, 1, 0, 2]
    expected6 = 2
    result6 = sol.minDeques(arr6)
    assert result6 == expected6, f"Test 6 Failed: Expected {expected6}, got {result6}"
    
    # Edge Case: Large values (within integer limits)
    arr7 = [10**9, 5*10**8, 2*10**9]
    expected7 = 3
    result7 = sol.minDeques(arr7)
    assert result7 == expected7, f"Test 7 Failed: Expected {expected7}, got {result7}"
    
    # Performance Check: Large random-ish input (distinct integers)
    import random
    large_arr = list(range(10**5))
    # Shuffle to make it harder than sorted case but not reverse sorted
    random.seed(42)
    random.shuffle(large_arr)
    
    start_time = __import__('time').perf_counter()
    result_perf = sol.minDeques(large_arr)
    end_time = __import__('time').perf_counter()
    duration = end_time - start_time
    
    assert result_perf == len(large_arr), f"Performance test logic failed: Expected {len(large_arr)}, got {result_perf}"
    assert duration < 0.5, f"Performance test failed: Took {duration:.4f}s, limit is 0.5s"

if __name__ == "__main__":
    try:
        run_tests()
        print("ALL_TESTS_PASSED")
    except AssertionError as e:
        print(f"TEST FAILED: {e}")
        sys.exit(1)
