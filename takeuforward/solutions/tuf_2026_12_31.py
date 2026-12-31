class Solution:
    def numSubarraysWithSum(self, nums, goal):
        count = 0
        prefix_sum = 0
        prefix_sum_count = {0: 1}
        
        for num in nums:
            prefix_sum += num
            if prefix_sum - goal in prefix_sum_count:
                count += prefix_sum_count[prefix_sum - goal]
            if prefix_sum in prefix_sum_count:
                prefix_sum_count[prefix_sum] += 1
            else:
                prefix_sum_count[prefix_sum] = 1
        
        return count
