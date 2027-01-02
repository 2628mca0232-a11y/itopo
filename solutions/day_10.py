class Solution:
    def countSubarrays(self, arr, l, r):
        n = len(arr)
        count = 0
        start = 0
        valid_subarray_count = 0
        
        for end in range(n):
            if arr[end] >= l and arr[end] <= r:
                valid_subarray_count += 1
            else:
                valid_subarray_count = 0
            
            count += valid_subarray_count
        
        return count
