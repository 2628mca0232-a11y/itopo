class Solution:
    def countSubarrays(self, arr, l, r):
        count = 0
        left = 0
        max_in_window = float('-inf')
        valid_subarray_count = 0
        
        for right in range(len(arr)):
            max_in_window = max(max_in_window, arr[right])
            
            while max_in_window > r:
                max_in_window = max(max_in_window, arr[left])
                left += 1
                valid_subarray_count = 0
            
            if max_in_window >= l:
                valid_subarray_count += 1
                count += valid_subarray_count
        
        return count
