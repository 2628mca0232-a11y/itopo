# VERIFIED_SOLUTION
class Solution:
    def minSubsets(self, arr: list[int]) -> int:
        if not arr:
            return 0
        count = {}
        for num in arr:
            count[num] = count.get(num, 0) + 1
        return max(count.values())
