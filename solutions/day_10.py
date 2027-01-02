class Solution:
    def countSubarrays(self, arr, l, r):
        n = len(arr)
        left = -1
        right = 0
        count = 0
        max_in_subarray = float('-inf')
        
        while right < n:
            if arr[right] >= l and arr[right] <= r:
                max_in_subarray = max(max_in_subarray, arr[right])
                count += (right - left)
            else:
                while left < right and max_in_subarray > r:
                    left += 1
                    if left < right:
                        max_in_subarray = max(arr[left:right+1])
                if left < right:
                    max_in_subarray = max(max_in_subarray, arr[right])
                    count += (right - left)
            
            right += 1
        
        return count
