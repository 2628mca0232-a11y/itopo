class Solution:
    def bitonicArray(self, n: int, l: int, r: int) -> list[int]:
        if n < 3:
            return [-1]
        
        result = []
        
        # Construct the increasing part
        peak = r
        result.append(peak)
        
        # Construct the decreasing part
        for i in range(peak - 1, l - 1, -1):
            result.append(i)
        
        # If the length of the result is less than n, return -1
        if len(result) != n:
            return [-1]
        
        return result
