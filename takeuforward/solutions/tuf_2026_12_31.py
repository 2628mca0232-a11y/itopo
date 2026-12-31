class Solution:
    def numSubarraysWithSum(self, nums, goal):
        def atMost(k):
            count = 0
            left = 0
            for right in range(len(nums)):
                k -= nums[right]
                while k < 0:
                    k += nums[left]
                    left += 1
                count += right - left + 1
            return count
        
        return atMost(goal) - atMost(goal - 1)
