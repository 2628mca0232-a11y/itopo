class Solution:
    def minSubsets(self, arr: list[int]) -> int:
        # Count occurrences of each element
        count = {}
        for num in arr:
            if num in count:
                count[num] += 1
            else:
                count[num] = 1
        
        # The number of subsets is the maximum count of any element
        return max(count.values())
