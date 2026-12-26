class Solution:
    def minDeques(self, arr: list[int]) -> int:
        if not arr:
            return 0
        
        n = len(arr)
        dp = [1] * n  # dp[i] = minimum deques needed for arr[0...i]
        
        for i in range(1, n):
            prev = i - 1
            while prev >= 0 and arr[prev] > arr[i]:
                prev -= 1
            
            if prev == -1:
                dp[i] = dp[prev + 1] + 1
            else:
                dp[i] = min(dp[i], dp[prev] + 1)
        
        return dp[n - 1]
