class Solution:
    def minSubsets(self, arr: list[int]) -> int:
        seen = set()
        subsets = 0
        
        for num in arr:
            if num in seen:
                subsets += 1
                seen = set()  # Reset the seen set for the new subset
            seen.add(num)
        
        return subsets + 1
